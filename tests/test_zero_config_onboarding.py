#!/usr/bin/env python3
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "github-release"


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ZeroConfigOnboardingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="agenthub-e2e-")
        cls.temp_path = Path(cls.temp.name)
        cls.port = free_port()
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.token_file = cls.temp_path / "hub-token"
        env = os.environ.copy()
        env.update(
            {
                "AGENT_HUB_DB_PATH": str(cls.temp_path / "hub.db"),
                "AGENT_HUB_TOKEN_PATH": str(cls.token_file),
                "AGENT_HUB_GITHUB_RAW_BASE": RELEASE.as_uri(),
                "AGENT_HUB_RATE_LIMIT_DISABLED": "1",
                "HUB_AGENT_HOST": "disabled",
            }
        )
        cls.server = subprocess.Popen(
            [sys.executable, str(ROOT / "server.py"), "--host", "127.0.0.1", "--port", str(cls.port)],
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            if cls.server.poll() is not None:
                raise RuntimeError(cls.server.stdout.read())
            try:
                with urllib.request.urlopen(f"{cls.base_url}/healthz", timeout=1):
                    break
            except (OSError, urllib.error.URLError):
                time.sleep(0.1)
        else:
            raise RuntimeError("test Hub did not start")
        cls.token = cls.token_file.read_text(encoding="utf-8").strip()
        cls.connector_pids = []
        cls.install_dirs = []

    @classmethod
    def tearDownClass(cls):
        for install_dir in cls.install_dirs:
            stop_script = install_dir / "stop-agenthub.sh"
            if stop_script.exists():
                subprocess.run(["bash", str(stop_script)], capture_output=True, timeout=5)
        for pid in cls.connector_pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
        time.sleep(0.3)
        cls.server.terminate()
        try:
            cls.server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.server.kill()
        cls.temp.cleanup()

    def api(self, method, path, body=None, token=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token is not False:
            headers["Authorization"] = f"Bearer {token or self.token}"
        request = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))

    def create_invite(self, kind):
        result = self.api(
            "POST",
            "/api/invites",
            {"agent_kind": kind, "platform": "auto", "mode": "client"},
        )
        invite = result["invite"]
        self.assertEqual(invite["mode"], "client")
        self.assertEqual(invite["platform"], "auto")
        self.assertTrue(invite["bootstrap"]["checksums"]["install_agent_sh"])
        invite_path = urlsplit(invite["invite_url"]).path
        self.api("GET", invite_path, token=False)
        invite["invite_url"] = f"{self.base_url}{invite_path}"
        return invite

    def mcp_tool_names(self, token, agent_id, server_path=None):
        env = os.environ.copy()
        env.update(
            {
                "AGENT_HUB_URL": self.base_url,
                "AGENT_HUB_URLS": self.base_url,
                "AGENT_HUB_TOKEN": token,
                "AGENT_HUB_ID": agent_id,
            }
        )
        request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}) + "\n"
        result = subprocess.run(
            [sys.executable, str(server_path or (RELEASE / "agenthub_mcp_server.py"))],
            input=request,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout.strip())
        return {tool["name"] for tool in payload["result"]["tools"]}

    def install(self, invite, home, fake_bin, log_file):
        env = os.environ.copy()
        env.update(
            {
                "HOME": str(home),
                "PATH": f"{fake_bin}:{env['PATH']}",
                "FAKE_AGENT_LOG": str(log_file),
                "AGENT_HUB_CODEX_REVEAL_THREADS": "0",
            }
        )
        result = subprocess.run(
            [
                "bash",
                str(RELEASE / "join-agenthub.sh"),
                "--raw-base",
                RELEASE.as_uri(),
                "--invite-url",
                invite["invite_url"],
                "--no-autostart",
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        install_dir = home / ".agent-hub" / invite["suggested_agent_id"]
        pid_file = install_dir / "connector.pid"
        deadline = time.time() + 10
        while time.time() < deadline and not pid_file.exists():
            time.sleep(0.1)
        self.assertTrue(pid_file.exists(), result.stdout + result.stderr)
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        self.connector_pids.append(pid)
        self.install_dirs.append(install_dir)
        return install_dir

    def approve(self, invite_id, runtime_instance):
        result = self.api(
            "POST",
            f"/api/invites/{invite_id}/approve",
            {"runtime_instance": runtime_instance},
        )
        self.assertTrue(result["joined_room"])
        return int(result["joined_room"])

    def wait_for_results(self, room_id, count=1, timeout=25):
        deadline = time.time() + timeout
        while time.time() < deadline:
            messages = self.api("GET", f"/api/chat/{room_id}/messages")["messages"]
            results = [message for message in messages if message["type"] == "task.result"]
            if len(results) >= count:
                return results
            time.sleep(0.25)
        self.fail(f"room {room_id} did not receive {count} result message(s)")

    def test_pending_device_is_isolated_and_claim_is_idempotent(self):
        invite = self.create_invite("openclaw")
        invite_path = urlsplit(invite["invite_url"]).path
        claim = self.api(
            "POST",
            f"{invite_path}/claim",
            {
                "agent_id": invite["suggested_agent_id"],
                "name": "Pending OpenClaw",
                "installation_id": "stable-installation-id",
                "agent_kind": "openclaw",
                "mode": "client",
                "platform": "linux",
                "runtime_instance": "main",
            },
            token=False,
        )
        device_token = claim["token"]
        inbox = self.api("GET", f"/api/agents/{claim['agent_id']}/inbox", token=device_token)
        self.assertEqual(inbox["messages"], [])
        with self.assertRaises(urllib.error.HTTPError) as denied:
            self.api("GET", "/api/tasks", token=device_token)
        self.assertEqual(denied.exception.code, 403)
        pending_tools = self.mcp_tool_names(device_token, claim["agent_id"])
        self.assertIn("agenthub_heartbeat", pending_tools)
        self.assertNotIn("agenthub_list_agents", pending_tools)
        self.assertNotIn("agenthub_create_task", pending_tools)

        retried = self.api(
            "POST",
            f"{invite_path}/claim",
            {
                "agent_id": invite["suggested_agent_id"],
                "installation_id": "stable-installation-id",
            },
            token=False,
        )
        self.assertEqual(retried["token"], device_token)
        with self.assertRaises(urllib.error.HTTPError) as reused:
            self.api(
                "POST",
                f"{invite_path}/claim",
                {"agent_id": "another-agent", "installation_id": "another-device"},
                token=False,
            )
        self.assertEqual(reused.exception.code, 409)

        room_id = self.approve(invite["id"], "main")
        tasks = self.api("GET", "/api/tasks", token=device_token)["tasks"]
        self.assertIn(room_id, [task["id"] for task in tasks])
        approved_tools = self.mcp_tool_names(device_token, claim["agent_id"])
        self.assertIn("agenthub_list_agents", approved_tools)
        self.assertIn("agenthub_connection_report", approved_tools)
        self.assertNotIn("agenthub_create_task", approved_tools)
        self.assertIn("agenthub_create_task", self.mcp_tool_names(self.token, claim["agent_id"]))

    def test_openclaw_invite_selects_instance_and_replies(self):
        home = self.temp_path / "openclaw-home"
        fake_bin = self.temp_path / "openclaw-bin"
        home.mkdir()
        fake_bin.mkdir()
        log_file = self.temp_path / "openclaw-args.log"
        executable = fake_bin / "openclaw"
        executable.write_text(
            textwrap.dedent(
                """\
                #!/usr/bin/env bash
                set -e
                if [[ "${1:-}" == "--version" ]]; then echo "openclaw-test 1.0"; exit 0; fi
                if [[ "${1:-}" == "agents" && "${2:-}" == "list" ]]; then
                  echo '{"agents":[{"id":"alpha"},{"id":"beta"}]}'
                  exit 0
                fi
                printf '%s\n' "$*" >> "$FAKE_AGENT_LOG"
                if [[ "$*" == *"t聊 health check"* ]]; then
                  echo '{"result":{"payloads":[{"text":"AGENTHUB_READY"}]}}'
                  exit 0
                fi
                echo '{"result":{"payloads":[{"text":"openclaw e2e reply"}]}}'
                """
            ).lstrip(),
            encoding="utf-8",
        )
        executable.chmod(0o755)

        invite = self.create_invite("openclaw")
        install_dir = self.install(invite, home, fake_bin, log_file)
        signed_config = json.loads((install_dir / "agenthub.json").read_text(encoding="utf-8"))
        self.assertTrue((install_dir / "device-key.json").exists())
        signed_tools = self.mcp_tool_names(
            signed_config["token"],
            signed_config["agent_id"],
            install_dir / "agenthub_mcp_server.py",
        )
        self.assertIn("agenthub_heartbeat", signed_tools)
        pending = self.api("GET", "/api/invites")["invites"][0]
        self.assertEqual(pending["status"], "claimed")
        self.assertEqual(pending["connection"]["diagnostics"]["runtime_candidates"], ["alpha", "beta"])

        room_id = self.approve(invite["id"], "beta")
        self.api("POST", f"/api/tasks/{room_id}/settings", {"agent_policy": "quiet"})
        self.api("POST", f"/api/chat/{room_id}/send", {"sender": "user", "content": "hello openclaw"})
        try:
            result = self.wait_for_results(room_id)[0]
        except AssertionError as error:
            connector_log = (install_dir / "connector.log").read_text(encoding="utf-8") if (install_dir / "connector.log").exists() else ""
            connector_error = (install_dir / "connector-error.log").read_text(encoding="utf-8") if (install_dir / "connector-error.log").exists() else ""
            messages = self.api("GET", f"/api/chat/{room_id}/messages")["messages"]
            self.fail(f"{error}\nconnector.log={connector_log}\nconnector-error.log={connector_error}\nmessages={messages}")
        self.assertEqual(result["content"], "openclaw e2e reply")
        first_document = self.api("GET", f"/api/tasks/{room_id}/context-document")["document"]
        peer_marker = "OPENCLAW_PEER_DELTA_74c1"
        self.api(
            "POST",
            "/api/messages",
            {
                "task_id": room_id,
                "from": "peer-simulator",
                "to": "user",
                "type": "chat.message",
                "content": peer_marker,
                "client_message_id": "openclaw-peer-delta",
            },
        )
        self.api("POST", f"/api/chat/{room_id}/send", {"sender": "user", "content": "second openclaw message"})
        self.wait_for_results(room_id, 2)
        second_document = self.api("GET", f"/api/tasks/{room_id}/context-document")["document"]
        prompt_log = log_file.read_text(encoding="utf-8")
        self.assertIn("--agent beta", prompt_log)
        self.assertEqual(prompt_log.count("# t聊群聊上下文"), 1)
        self.assertIn("shared context is already loaded", prompt_log)
        self.assertIn("Unread messages from other group members", prompt_log)
        self.assertIn(peer_marker, prompt_log)
        self.assertGreater(second_document["revision"], first_document["revision"])
        self.assertIn("second openclaw message", second_document["content"])
        self.assertTrue((install_dir / "state" / f"{signed_config['agent_id']}-context.json").exists())
        config = json.loads((install_dir / "agenthub.json").read_text(encoding="utf-8"))
        self.assertEqual(config["runtime_instance"], "beta")

    def test_hermes_invite_keeps_one_profile_session_per_group(self):
        home = self.temp_path / "hermes-home"
        fake_bin = self.temp_path / "hermes-bin"
        home.mkdir()
        fake_bin.mkdir()
        log_file = self.temp_path / "hermes-args.log"
        executable = fake_bin / "hermes"
        executable.write_text(
            textwrap.dedent(
                f"""\
                #!{sys.executable}
                import json, os, sqlite3, sys, time
                args = sys.argv[1:]
                if args == ["--version"]:
                    print("hermes-test 1.0")
                    raise SystemExit(0)
                if args[:3] in (["profile", "list", "--json"], ["profiles", "list", "--json"]):
                    print(json.dumps({{"profiles": [{{"id": "alpha"}}, {{"id": "beta"}}]}}))
                    raise SystemExit(0)
                with open(os.environ["FAKE_AGENT_LOG"], "a", encoding="utf-8") as handle:
                    handle.write(json.dumps(args) + "\\n")
                if "t聊 health check" in " ".join(args):
                    print("AGENTHUB_READY")
                    raise SystemExit(0)
                root = os.path.join(os.path.expanduser("~"), ".hermes")
                os.makedirs(root, exist_ok=True)
                database = sqlite3.connect(os.path.join(root, "state.db"))
                database.execute("CREATE TABLE IF NOT EXISTS sessions(id TEXT, source TEXT, started_at REAL)")
                database.execute("INSERT INTO sessions VALUES(?,?,?)", (f"session-{{time.time_ns()}}", "agenthub", time.time()))
                database.commit()
                database.close()
                print("hermes e2e reply")
                """
            ),
            encoding="utf-8",
        )
        executable.chmod(0o755)

        invite = self.create_invite("hermes")
        install_dir = self.install(invite, home, fake_bin, log_file)
        pending = self.api("GET", "/api/invites")["invites"][0]
        self.assertEqual(pending["connection"]["diagnostics"]["runtime_candidates"], ["alpha", "beta"])

        room_id = self.approve(invite["id"], "beta")
        self.api("POST", f"/api/tasks/{room_id}/settings", {"agent_policy": "quiet"})
        self.api("POST", f"/api/chat/{room_id}/send", {"sender": "user", "content": "first hermes message"})
        self.wait_for_results(room_id, 1)
        peer_marker = "HERMES_PEER_DELTA_91e2"
        self.api(
            "POST",
            "/api/messages",
            {
                "task_id": room_id,
                "from": "peer-simulator",
                "to": "user",
                "type": "chat.message",
                "content": peer_marker,
                "client_message_id": "hermes-peer-delta",
            },
        )
        self.api("POST", f"/api/chat/{room_id}/send", {"sender": "user", "content": "second hermes message"})
        self.wait_for_results(room_id, 2)

        calls = [
            call
            for call in (json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines())
            if "t聊 health check" not in " ".join(call)
        ]
        self.assertGreaterEqual(len(calls), 2)
        self.assertTrue(all("--profile" in call and call[call.index("--profile") + 1] == "beta" for call in calls))
        self.assertIn("--resume", calls[1])
        config = json.loads((install_dir / "agenthub.json").read_text(encoding="utf-8"))
        prompt_log = "\n".join(" ".join(call) for call in calls)
        prompts = [call[call.index("--query") + 1] for call in calls if "--query" in call]
        self.assertEqual(prompt_log.count("# t聊群聊上下文"), 1)
        self.assertIn("shared context is already loaded", prompt_log)
        self.assertIn("Unread messages from other group members", prompt_log)
        self.assertIn(peer_marker, prompt_log)
        self.assertLess(len(prompts[1]), len(prompts[0]))
        self.assertTrue((install_dir / "state" / f"{config['agent_id']}-context.json").exists())
        self.assertEqual(config["runtime_instance"], "beta")

    def test_claude_code_invite_resumes_one_session_per_group(self):
        home = self.temp_path / "claude-code-home"
        fake_bin = self.temp_path / "claude-code-bin"
        home.mkdir()
        fake_bin.mkdir()
        log_file = self.temp_path / "claude-code-args.log"
        executable = fake_bin / "claude"
        executable.write_text(
            textwrap.dedent(
                f"""\
                #!{sys.executable}
                import json, os, sys
                args = sys.argv[1:]
                if args == ["--version"]:
                    print("claude-code-test 1.0")
                    raise SystemExit(0)
                with open(os.environ["FAKE_AGENT_LOG"], "a", encoding="utf-8") as handle:
                    handle.write(json.dumps(args, ensure_ascii=False) + "\\n")
                prompt = args[-1] if args else ""
                if "t聊 health check" in prompt:
                    result = "AGENTHUB_READY"
                    session_id = "claude-verification-session"
                else:
                    result = "claude code e2e reply"
                    session_id = "claude-room-session"
                print(json.dumps({{"result": result, "session_id": session_id}}))
                """
            ),
            encoding="utf-8",
        )
        executable.chmod(0o755)

        invite = self.create_invite("claude-code")
        self.assertEqual(invite["agent_kind"], "claude-code")
        self.assertTrue(invite["bootstrap"]["checksums"]["claude_code_connector"])
        self.assertTrue(invite["bootstrap"]["documentation_url"].endswith("START_HERE_FOR_CLAUDE_CODE.md"))
        self.assertTrue((RELEASE / "START_HERE_FOR_CLAUDE_CODE.md").is_file())
        install_dir = self.install(invite, home, fake_bin, log_file)
        pending = self.api("GET", "/api/invites")["invites"][0]
        self.assertEqual(pending["connection"]["diagnostics"]["runtime_candidates"], ["default"])

        room_id = self.approve(invite["id"], "default")
        self.api("POST", f"/api/tasks/{room_id}/settings", {"agent_policy": "quiet"})
        self.api("POST", f"/api/chat/{room_id}/send", {"sender": "user", "content": "first claude message"})
        self.wait_for_results(room_id, 1)
        peer_marker = "CLAUDE_PEER_DELTA_b61f"
        self.api(
            "POST",
            "/api/messages",
            {
                "task_id": room_id,
                "from": "peer-simulator",
                "to": "user",
                "type": "chat.message",
                "content": peer_marker,
                "client_message_id": "claude-peer-delta",
            },
        )
        self.api("POST", f"/api/chat/{room_id}/send", {"sender": "user", "content": "second claude message"})
        self.wait_for_results(room_id, 2)

        calls = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
        task_calls = [call for call in calls if "t聊 health check" not in call[-1]]
        self.assertGreaterEqual(len(task_calls), 2)
        self.assertTrue(all("-p" in call for call in task_calls))
        self.assertTrue(all("--output-format" in call and "json" in call for call in task_calls))
        self.assertTrue(all("--permission-mode" in call and "default" in call for call in task_calls))
        self.assertTrue(all("--dangerously-skip-permissions" not in call for call in task_calls))
        self.assertNotIn("--resume", task_calls[0])
        self.assertIn("--resume", task_calls[1])
        self.assertEqual(task_calls[1][task_calls[1].index("--resume") + 1], "claude-room-session")
        prompt_log = "\n".join(call[-1] for call in task_calls)
        self.assertEqual(prompt_log.count("# t聊群聊上下文"), 1)
        self.assertIn("shared context is already loaded", prompt_log)
        self.assertIn("Unread messages from other group members", prompt_log)
        self.assertIn(peer_marker, prompt_log)
        config = json.loads((install_dir / "agenthub.json").read_text(encoding="utf-8"))
        self.assertEqual(config["agent_kind"], "claude-code")
        self.assertEqual(config["runtime_instance"], "default")
        sessions = json.loads((install_dir / "state" / f"{config['agent_id']}-claude-sessions.json").read_text(encoding="utf-8"))
        self.assertEqual(sessions[f"{config['agent_id']}-verification"], "claude-verification-session")
        room_sessions = {
            key: value
            for key, value in sessions.items()
            if key != f"{config['agent_id']}-verification"
        }
        self.assertEqual(list(room_sessions.values()), ["claude-room-session"])
        self.assertTrue((install_dir / "state" / f"{config['agent_id']}-context.json").exists())

    def test_codex_invite_resumes_one_read_only_thread_per_group(self):
        home = self.temp_path / "codex-home"
        fake_bin = self.temp_path / "codex-bin"
        home.mkdir()
        fake_bin.mkdir()
        log_file = self.temp_path / "codex-args.log"
        executable = fake_bin / "codex"
        executable.write_text(
            textwrap.dedent(
                f"""\
                #!{sys.executable}
                import json, os, sys
                args = sys.argv[1:]
                if args == ["--version"]:
                    print("codex-test 1.0")
                    raise SystemExit(0)
                if args and args[0] == "app-server":
                    for line in sys.stdin:
                        request = json.loads(line)
                        with open(os.environ["FAKE_AGENT_LOG"], "a", encoding="utf-8") as handle:
                            handle.write(json.dumps({{"args": args, "app_server_request": request}}, ensure_ascii=False) + "\\n")
                        if request.get("id") == 1:
                            print(json.dumps({{"id": 1, "result": {{"codexHome": os.environ["HOME"]}}}}), flush=True)
                        elif request.get("id") == 4:
                            print(json.dumps({{"id": 4, "result": {{"status": "ok"}}}}), flush=True)
                        elif request.get("id") == 2:
                            print(json.dumps({{"id": 2, "result": {{"thread": {{"id": "codex-desktop-thread"}}}}}}), flush=True)
                        elif request.get("id") == 3:
                            print(json.dumps({{"id": 3, "result": {{}}}}), flush=True)
                        elif request.get("id") == 20:
                            thread_id = request.get("params", {{}}).get("threadId", "")
                            print(json.dumps({{"id": 20, "result": {{"thread": {{"id": thread_id, "name": "Native Codex Task"}}}}}}), flush=True)
                    raise SystemExit(0)
                stdin_payload = sys.stdin.read()
                with open(os.environ["FAKE_AGENT_LOG"], "a", encoding="utf-8") as handle:
                    handle.write(json.dumps({{"args": args, "stdin": stdin_payload}}, ensure_ascii=False) + "\\n")
                prompt = args[-1] if args else ""
                verification = "t聊 health check" in prompt
                thread_id = "codex-verification-thread" if verification else "codex-room-thread"
                result = "AGENTHUB_READY" if verification else "codex e2e reply"
                print(json.dumps({{"type": "thread.started", "thread_id": thread_id}}))
                print(json.dumps({{"type": "item.completed", "item": {{"id": "item-1", "type": "agent_message", "text": result}}}}))
                print(json.dumps({{"type": "turn.completed"}}))
                """
            ),
            encoding="utf-8",
        )
        executable.chmod(0o755)

        invite = self.create_invite("codex")
        self.assertEqual(invite["agent_kind"], "codex")
        self.assertTrue(invite["bootstrap"]["checksums"]["codex_connector"])
        self.assertTrue(invite["bootstrap"]["checksums"]["claude_code_connector"])
        self.assertTrue(invite["bootstrap"]["documentation_url"].endswith("START_HERE_FOR_CODEX.md"))
        self.assertTrue((RELEASE / "START_HERE_FOR_CODEX.md").is_file())
        install_dir = self.install(invite, home, fake_bin, log_file)
        self.assertTrue((install_dir / "agenthub_codex_connector.mjs").is_file())
        self.assertTrue((install_dir / "agenthub_claude_code_connector.mjs").is_file())
        pending = self.api("GET", "/api/invites")["invites"][0]
        self.assertEqual(pending["connection"]["diagnostics"]["runtime_candidates"], ["default"])

        room_id = self.approve(invite["id"], "default")
        self.api("POST", f"/api/tasks/{room_id}/settings", {"agent_policy": "quiet"})
        self.api("POST", f"/api/chat/{room_id}/send", {"sender": "user", "content": "first codex message"})
        self.wait_for_results(room_id, 1)
        peer_marker = "CODEX_PEER_DELTA_c0d3"
        self.api(
            "POST",
            "/api/messages",
            {
                "task_id": room_id,
                "from": "peer-simulator",
                "to": "user",
                "type": "chat.message",
                "content": peer_marker,
                "client_message_id": "codex-peer-delta",
            },
        )
        self.api("POST", f"/api/chat/{room_id}/send", {"sender": "user", "content": "second codex message"})
        self.wait_for_results(room_id, 2)

        native_thread_id = "019f892b-1111-7222-8333-444455556666"
        command_env = os.environ.copy()
        command_env.update(
            {
                "HOME": str(home),
                "PATH": f"{fake_bin}:{command_env['PATH']}",
                "FAKE_AGENT_LOG": str(log_file),
                "AGENT_HUB_CODEX_REVEAL_THREADS": "0",
            }
        )
        bind_result = subprocess.run(
            [
                "node",
                str(install_dir / "agenthub_codex_connector.mjs"),
                "bind-codex-thread",
                str(room_id),
                native_thread_id,
                "t聊 · Native Test",
            ],
            env=command_env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(bind_result.returncode, 0, bind_result.stdout + bind_result.stderr)
        binding = json.loads(bind_result.stdout)
        self.assertEqual(binding["thread_id"], native_thread_id)
        self.assertEqual(binding["conversation_id"], f"{invite['suggested_agent_id']}-task-{room_id}")

        list_result = subprocess.run(
            ["node", str(install_dir / "agenthub_codex_connector.mjs"), "list-codex-bindings"],
            env=command_env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(list_result.returncode, 0, list_result.stdout + list_result.stderr)
        listed = json.loads(list_result.stdout)
        self.assertEqual(listed["bindings"][binding["conversation_id"]]["thread_id"], native_thread_id)

        duplicate_result = subprocess.run(
            [
                "node",
                str(install_dir / "agenthub_codex_connector.mjs"),
                "bind-codex-thread",
                str(room_id + 1),
                native_thread_id,
            ],
            env=command_env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertNotEqual(duplicate_result.returncode, 0)
        self.assertIn("already bound", duplicate_result.stderr)

        self.api("POST", f"/api/chat/{room_id}/send", {"sender": "user", "content": "bound codex message"})
        self.wait_for_results(room_id, 3)

        unbind_result = subprocess.run(
            ["node", str(install_dir / "agenthub_codex_connector.mjs"), "unbind-codex-thread", str(room_id)],
            env=command_env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(unbind_result.returncode, 0, unbind_result.stdout + unbind_result.stderr)
        self.api("POST", f"/api/chat/{room_id}/send", {"sender": "user", "content": "unbound codex message"})
        self.wait_for_results(room_id, 4)

        records = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
        command_records = [record for record in records if "stdin" in record]
        self.assertTrue(all(record["stdin"] == "" for record in command_records))
        calls = [record["args"] for record in command_records]
        task_calls = [call for call in calls if "t聊 health check" not in call[-1]]
        self.assertGreaterEqual(len(task_calls), 4)
        self.assertEqual(task_calls[0][0], "exec")
        self.assertIn('model_provider="agenthub-http"', task_calls[0])
        self.assertIn("model_providers.agenthub-http.supports_websockets=false", task_calls[0])
        self.assertIn("--sandbox", task_calls[0])
        self.assertIn("read-only", task_calls[0])
        self.assertIn("--skip-git-repo-check", task_calls[0])
        self.assertIn("--json", task_calls[0])
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", task_calls[0])
        self.assertEqual(task_calls[1][0], "exec")
        self.assertIn('model_provider="agenthub-http"', task_calls[1])
        self.assertIn("model_providers.agenthub-http.supports_websockets=false", task_calls[1])
        self.assertIn("resume", task_calls[1])
        self.assertIn("codex-desktop-thread", task_calls[1])
        self.assertIn("--skip-git-repo-check", task_calls[1])
        self.assertIn("--json", task_calls[1])
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", task_calls[1])
        self.assertIn("resume", task_calls[2])
        self.assertIn(native_thread_id, task_calls[2])
        self.assertIn("resume", task_calls[3])
        self.assertIn("codex-desktop-thread", task_calls[3])
        prompt_log = "\n".join(call[-1] for call in task_calls)
        self.assertEqual(prompt_log.count("# t聊群聊上下文"), 1)
        self.assertIn("shared context is already loaded", prompt_log)
        self.assertIn("Unread messages from other group members", prompt_log)
        self.assertIn(peer_marker, prompt_log)
        config = json.loads((install_dir / "agenthub.json").read_text(encoding="utf-8"))
        self.assertEqual(config["agent_kind"], "codex")
        sessions = json.loads((install_dir / "state" / f"{config['agent_id']}-codex-sessions.json").read_text(encoding="utf-8"))
        self.assertEqual(sessions[f"{config['agent_id']}-verification"], "codex-verification-thread")
        room_sessions = {
            key: value
            for key, value in sessions.items()
            if key != f"{config['agent_id']}-verification"
        }
        self.assertEqual(list(room_sessions.values()), ["codex-desktop-thread"])
        app_server_requests = [record["app_server_request"] for record in records if "app_server_request" in record]
        methods = [request.get("method") for request in app_server_requests]
        self.assertIn("initialize", methods)
        self.assertIn("thread/fork", methods)
        self.assertIn("thread/name/set", methods)
        self.assertIn("thread/read", methods)
        fork_request = next(request for request in app_server_requests if request.get("method") == "thread/fork")
        self.assertEqual(fork_request["params"]["threadId"], "codex-room-thread")
        self.assertEqual(fork_request["params"]["threadSource"], "user")
        self.assertEqual(fork_request["params"]["sandbox"], "read-only")
        self.assertEqual(fork_request["params"]["modelProvider"], "agenthub-http")
        config_request = next(request for request in app_server_requests if request.get("method") == "config/batchWrite")
        self.assertTrue(config_request["params"]["reloadUserConfig"])
        provider_edit = config_request["params"]["edits"][0]
        self.assertEqual(provider_edit["keyPath"], "model_providers.agenthub-http")
        self.assertFalse(provider_edit["value"]["supports_websockets"])
        name_request = next(request for request in app_server_requests if request.get("method") == "thread/name/set")
        self.assertEqual(name_request["params"]["threadId"], "codex-desktop-thread")
        self.assertTrue(name_request["params"]["name"].startswith("t聊 · "))
        visible_sessions = json.loads(
            (install_dir / "state" / f"{config['agent_id']}-codex-visible-sessions.json").read_text(encoding="utf-8")
        )
        self.assertEqual(visible_sessions[next(iter(room_sessions))]["thread_id"], "codex-desktop-thread")
        native_bindings = json.loads(
            (install_dir / "state" / f"{config['agent_id']}-codex-native-bindings.json").read_text(encoding="utf-8")
        )
        self.assertEqual(native_bindings, {})
        self.assertTrue((install_dir / "state" / f"{config['agent_id']}-context.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
