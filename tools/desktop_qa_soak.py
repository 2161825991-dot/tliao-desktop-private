#!/usr/bin/env python3
import argparse
import datetime as dt
import json
import re
import sqlite3
import stat
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path


def process_count(pattern):
    result = subprocess.run(
        ["/usr/bin/pgrep", "-f", pattern],
        capture_output=True,
        text=True,
        check=False,
    )
    return len([line for line in result.stdout.splitlines() if line.strip()])


def logical_hub_count():
    result = subprocess.run(
        ["/bin/ps", "ax", "-o", "pgid=,command="],
        capture_output=True,
        text=True,
        check=False,
    )
    groups = set()
    for line in result.stdout.splitlines():
        if "AgentHubServer" not in line or "--port 18765" not in line:
            continue
        group, _separator, _command = line.strip().partition(" ")
        if group.isdigit():
            groups.add(group)
    return len(groups)


def health(url):
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            payload = json.loads(response.read().decode("utf-8"))
            return response.status == 200 and payload.get("ok") is True, payload
    except (OSError, ValueError, urllib.error.URLError) as error:
        return False, {"error": type(error).__name__}


def database_report(path):
    if not path.is_file():
        return {"exists": False}
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10) as conn:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        counts = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("agents", "tasks", "messages", "events", "deliveries")
        }
        duplicate_client_ids = conn.execute(
            """SELECT COUNT(*) FROM (
                 SELECT from_agent, client_message_id
                 FROM messages
                 WHERE client_message_id IS NOT NULL
                 GROUP BY from_agent, client_message_id
                 HAVING COUNT(*) > 1
               )"""
        ).fetchone()[0]
        consistency = {
            "orphanDeliveries": conn.execute(
                """SELECT COUNT(*) FROM deliveries d
                   LEFT JOIN messages m ON m.id=d.message_id
                   WHERE m.id IS NULL"""
            ).fetchone()[0],
            "orphanMessageTasks": conn.execute(
                """SELECT COUNT(*) FROM messages m
                   LEFT JOIN tasks t ON t.id=m.task_id
                   WHERE m.task_id IS NOT NULL AND t.id IS NULL"""
            ).fetchone()[0],
            "orphanEventTasks": conn.execute(
                """SELECT COUNT(*) FROM events e
                   LEFT JOIN tasks t ON t.id=e.task_id
                   WHERE e.task_id IS NOT NULL AND t.id IS NULL"""
            ).fetchone()[0],
            "invalidDeliveryAgents": conn.execute(
                """SELECT COUNT(*) FROM deliveries d
                   LEFT JOIN agents a ON a.id=d.agent_id
                   WHERE a.id IS NULL"""
            ).fetchone()[0],
        }
    return {
        "exists": True,
        "integrity": integrity,
        "counts": counts,
        "duplicateClientIds": duplicate_client_ids,
        "consistency": consistency,
    }


def permission_report(profile):
    violations = []
    if not profile.is_dir():
        return {"profile": str(profile), "exists": False, "violations": ["missing profile"]}
    for path in [profile, *profile.rglob("*")]:
        try:
            metadata = path.stat()
        except OSError as error:
            violations.append(f"{path}: {type(error).__name__}")
            continue
        mode = stat.S_IMODE(metadata.st_mode)
        if path.is_dir():
            if mode & 0o077:
                violations.append(f"{path}: directory mode {mode:o}")
        elif path.is_file() and mode & 0o077:
            violations.append(f"{path}: file mode {mode:o}")
    return {
        "profile": str(profile),
        "exists": True,
        "violations": violations,
    }


def new_log_errors(path, offset):
    if not path.is_file():
        return []
    with path.open("rb") as handle:
        handle.seek(min(offset, path.stat().st_size))
        content = handle.read().decode("utf-8", errors="replace")
    pattern = re.compile(r"(?:Traceback|thread .* panicked|\\bERROR\\b)", re.IGNORECASE)
    return [line[:500] for line in content.splitlines() if pattern.search(line)]


def main():
    parser = argparse.ArgumentParser(description="t聊 QA background soak test")
    parser.add_argument("--duration-hours", type=float, default=24.0)
    parser.add_argument("--interval-seconds", type=float, default=30.0)
    parser.add_argument("--health-url", default="http://127.0.0.1:18765/healthz")
    parser.add_argument(
        "--database",
        type=Path,
        default=Path.home()
        / "Library"
        / "Application Support"
        / "t聊 QA"
        / "data"
        / "agent_hub.db",
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--profile",
        type=Path,
        default=Path.home() / "Library" / "Application Support" / "t聊 QA",
    )
    parser.add_argument(
        "--log",
        type=Path,
        default=Path.home()
        / "Library"
        / "Application Support"
        / "t聊 QA"
        / "logs"
        / "hub-sidecar.log",
    )
    args = parser.parse_args()
    if args.duration_hours <= 0 or args.interval_seconds < 1:
        raise SystemExit("duration and interval must be positive")

    started = dt.datetime.now(dt.timezone.utc).astimezone()
    deadline = time.monotonic() + args.duration_hours * 3600
    starting_database = database_report(args.database.expanduser().resolve())
    log_path = args.log.expanduser().resolve()
    log_offset = log_path.stat().st_size if log_path.is_file() else 0
    samples = []
    failures = []
    maximum_shells = 0
    maximum_hubs = 0
    while time.monotonic() < deadline:
        healthy, payload = health(args.health_url)
        # macOS pgrep uses POSIX ERE and does not understand the non-capturing
        # group syntax `(?:...)`. The stable bundle path is already specific
        # enough to identify the QA shell without matching the formal app.
        shell_count = process_count(
            r"/t聊 QA\.app/Contents/MacOS/tliao-desktop"
        )
        hub_count = logical_hub_count()
        maximum_shells = max(maximum_shells, shell_count)
        maximum_hubs = max(maximum_hubs, hub_count)
        sample = {
            "at": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(),
            "healthy": healthy,
            "shells": shell_count,
            "hubs": hub_count,
            "version": payload.get("version"),
        }
        samples.append(sample)
        if not healthy or shell_count != 1 or hub_count != 1:
            failures.append(sample)
        time.sleep(args.interval_seconds)

    database = database_report(args.database.expanduser().resolve())
    permissions = permission_report(args.profile.expanduser().resolve())
    log_errors = new_log_errors(log_path, log_offset)
    consistency_ok = all(
        value == 0 for value in database.get("consistency", {}).values()
    )
    report = {
        "startedAt": started.isoformat(),
        "completedAt": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(),
        "requestedHours": args.duration_hours,
        "samples": len(samples),
        "healthySamples": sum(1 for item in samples if item["healthy"]),
        "maximumShellProcesses": maximum_shells,
        "maximumHubProcesses": maximum_hubs,
        "failureSamples": failures,
        "startingDatabase": starting_database,
        "database": database,
        "permissions": permissions,
        "newLogErrors": log_errors,
        "passed": (
            not failures
            and maximum_shells == 1
            and maximum_hubs == 1
            and database.get("integrity") == "ok"
            and database.get("duplicateClientIds") == 0
            and consistency_ok
            and not permissions["violations"]
            and not log_errors
        ),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=False))
    raise SystemExit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
