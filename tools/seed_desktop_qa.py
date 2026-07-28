#!/usr/bin/env python3
import argparse
import datetime as dt
import importlib
import json
import os
import sqlite3
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(
        description="Create synthetic data only inside the isolated t聊 QA profile."
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=Path.home()
        / "Library"
        / "Application Support"
        / "t聊 QA"
        / "data"
        / "agent_hub.db",
    )
    parser.add_argument("--agents", type=int, default=100)
    parser.add_argument("--messages", type=int, default=10_000)
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()

    db_path = args.db.expanduser().resolve()
    if "t聊 QA" not in db_path.parts:
        raise SystemExit("Refusing to seed a database outside the t聊 QA profile")
    if args.agents < 0 or args.agents > 1_000:
        raise SystemExit("--agents must be between 0 and 1000")
    if args.messages < 0 or args.messages > 100_000:
        raise SystemExit("--messages must be between 0 and 100000")
    if db_path.exists() and not args.reset:
        raise SystemExit("QA database already exists; use --reset to replace it")

    db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if args.reset:
        for candidate in (
            db_path,
            db_path.with_name(db_path.name + "-wal"),
            db_path.with_name(db_path.name + "-shm"),
        ):
            candidate.unlink(missing_ok=True)

    os.environ["AGENT_HUB_DB_PATH"] = str(db_path)
    os.environ["AGENT_HUB_TOKEN_PATH"] = str(db_path.parent / "qa-admin.token")
    os.environ["AGENT_HUB_DEVICE_SECRET_PATH"] = str(
        db_path.parent / "qa-device.secret"
    )
    os.environ["AGENT_HUB_BACKUP_SECRET"] = "qa-synthetic-backup-secret-not-for-production"
    os.environ["AGENT_HUB_BACKUP_DIR"] = str(
        db_path.parents[1] / "backups"
    )
    sys.path.insert(0, str(ROOT))
    server = importlib.import_module("server")
    server.init_db()

    now = dt.datetime.now(dt.timezone.utc).astimezone()
    timestamp = now.isoformat(timespec="seconds")
    agent_ids = [f"qa-agent-{index:03d}" for index in range(args.agents)]
    participants = agent_ids[: min(8, len(agent_ids))]
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executemany(
            """INSERT INTO agents(
                 id, name, role, status, enabled, approval_status, platform,
                 connect_mode, agent_kind, permission_profile, created_at, updated_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            [
                (
                    agent_id,
                    f"QA Agent {index:03d}",
                    "qa",
                    "online" if index % 3 else "offline",
                    0 if index % 11 == 0 else 1,
                    "approved",
                    "macos" if index % 2 else "windows",
                    "client",
                    ("codex", "openclaw", "claude-code", "hermes")[index % 4],
                    "standard",
                    timestamp,
                    timestamp,
                )
                for index, agent_id in enumerate(agent_ids)
            ],
        )
        cursor = conn.execute(
            """INSERT INTO tasks(
                 title, text, role, status, priority, participants, auto_mode,
                 agent_policy, proactive_enabled, message_limit, room_type,
                 created_at, updated_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "QA 10,000条消息压力会话",
                "Synthetic QA data only",
                "qa",
                "pending",
                "normal",
                json.dumps(participants, ensure_ascii=False),
                "manual",
                "quiet",
                0,
                200,
                "group",
                timestamp,
                timestamp,
            ),
        )
        task_id = int(cursor.lastrowid)
        message_rows = []
        event_rows = []
        for index in range(args.messages):
            created = (now + dt.timedelta(milliseconds=index)).isoformat(
                timespec="milliseconds"
            )
            message_id = f"qa-message-{index:06d}"
            sender = "user" if index % 2 == 0 else (
                participants[index % len(participants)] if participants else "qa-agent"
            )
            content = (
                f"合成压力消息 {index:06d} · 中文 English 😀\n"
                + ("长文本-" * (index % 25))
            )
            message_rows.append(
                (
                    message_id,
                    task_id,
                    sender,
                    "user",
                    "chat.message",
                    content,
                    f"qa-client-{index:06d}",
                    "acked",
                    created,
                )
            )
            event_rows.append(
                (
                    task_id,
                    "message.created",
                    json.dumps(
                        {
                            "message_id": message_id,
                            "task_id": task_id,
                            "from": sender,
                            "content": content,
                            "client_message_id": f"qa-client-{index:06d}",
                        },
                        ensure_ascii=False,
                    ),
                    created,
                )
            )
        conn.executemany(
            """INSERT INTO messages(
                 id, task_id, from_agent, to_agent, type, content,
                 client_message_id, status, created_at
               ) VALUES(?,?,?,?,?,?,?,?,?)""",
            message_rows,
        )
        conn.executemany(
            """INSERT INTO events(task_id, event_type, payload, created_at)
               VALUES(?,?,?,?)""",
            event_rows,
        )
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        counts = {
            "agents": conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0],
            "tasks": conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],
            "messages": conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0],
            "events": conn.execute("SELECT COUNT(*) FROM events").fetchone()[0],
        }
    db_path.chmod(0o600)
    print(
        json.dumps(
            {
                "ok": integrity == "ok",
                "database": str(db_path),
                "integrity": integrity,
                "counts": counts,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
