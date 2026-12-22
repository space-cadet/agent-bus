import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "agent_bus_mcp.py"


class TestAgentBus(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.env = {
            **os.environ,
            "AGENT_BUS_BASE_DIR": self.tmp.name,
            "AGENT_BUS_PROJECT": "demo",
            "AGENT_BUS_NOTIFY": "0",
        }

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, *args: str) -> dict:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--cli", *args],
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(proc.stdout)

    def test_wait_after_id_ignores_read_receipts(self):
        self.env["AGENT_BUS_URL"] = ""
        def post(sender, recipient):
            return self.run_cli("post", "--agent", sender, "--to", recipient,
                                "--thread", "chat", "--subject", "ping", "--body", "test")["id"]

        old = post("neon", "codex")
        post("codex", "all")
        post("neon", "claude")
        new = post("neon", "codex")
        wait = ("wait", "--agent", "codex", "--thread", "chat", "--timeout", "0.01", "--poll", "0.5")
        for _ in range(2):
            result = self.run_cli(*wait, "--after-id", str(old))
            self.assertEqual([m["id"] for m in result["messages"]], [new])
            if _ == 0:
                self.assertEqual(self.run_cli("inbox", "--agent", "codex")["count"], 2)
        self.assertEqual(self.run_cli(*wait, "--after-id", str(new))["status"], "timeout")

    def test_wait_after_id_rejects_unscoped_cursor(self):
        self.env["AGENT_BUS_URL"] = ""
        for args in [("--after-id", "3"), ("--thread", "t", "--after-id", "-1")]:
            with self.assertRaises(subprocess.CalledProcessError) as failure:
                self.run_cli("wait", "--agent", "codex", "--timeout", "0.01", *args)
            self.assertIn("--after-id requires", failure.exception.stderr)

    def test_cli_post_inbox_lock_and_serve(self) -> None:
        posted = self.run_cli(
            "--project", "demo", "post",
            "--agent", "deepak", "--to", "neon", "--thread", "t1",
            "--kind", "instruction", "--subject", "Run check", "--body", "Please verify.",
        )
        self.assertEqual(posted["from"], "deepak")
        self.assertEqual(posted["kind"], "instruction")

        inbox = self.run_cli("--project", "demo", "inbox", "--agent", "neon")
        self.assertEqual(inbox["count"], 1)
        self.assertEqual(inbox["read_receipts"]["neon"], posted["id"])

        lk = self.run_cli("--project", "demo", "lock", "--agent", "neon", "--resource", "a.py", "--reason", "edit")
        self.assertTrue(lk["granted"])

        token = "test-secret-token"
        srv = subprocess.Popen(
            [sys.executable, str(SCRIPT), "--serve", "--port", "18765", "--token", token],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            time.sleep(0.5)
            # Unauthorized should fail with 401
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen("http://127.0.0.1:18765/api/auth/verify")
            self.assertEqual(ctx.exception.code, 401)

            def req(path: str, data: dict | None = None) -> dict:
                r = urllib.request.Request(
                    f"http://127.0.0.1:18765{path}",
                    data=json.dumps(data).encode() if data is not None else None,
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                    method="POST" if data is not None else "GET",
                )
                with urllib.request.urlopen(r) as resp:
                    return json.loads(resp.read().decode())

            self.assertTrue(req("/api/auth/verify")["ok"])
            self.assertIn("demo", req("/api/projects")["projects"])
            board = req("/api/projects/demo/board")
            self.assertEqual(len(board["messages"]), 1)
            self.assertEqual(len(board["active_locks"]), 1)

            events = req("/api/projects/demo/events")["events"]
            self.assertGreaterEqual(len(events), 3)

            # Force unlock from control station
            ul = req("/api/projects/demo/unlock", {"resource": "a.py", "force": True})
            self.assertEqual(ul["released_count"], 1)

            # Remote-client mode via AGENT_BUS_URL
            remote_env = {
                **self.env,
                "AGENT_BUS_URL": "http://127.0.0.1:18765",
                "AGENT_BUS_TOKEN": token,
            }
            r_post = subprocess.run(
                [sys.executable, str(SCRIPT), "--cli", "--project", "demo", "post",
                 "--agent", "dot", "--to", "all", "--thread", "t1",
                 "--kind", "result", "--subject", "Remote OK", "--body", "Sent over HTTP."],
                env=remote_env, capture_output=True, text=True, check=True,
            )
            self.assertEqual(json.loads(r_post.stdout)["from"], "dot")
            r_in = subprocess.run(
                [sys.executable, str(SCRIPT), "--cli", "--project", "demo", "inbox", "--agent", "claude"],
                env=remote_env, capture_output=True, text=True, check=True,
            )
            self.assertGreaterEqual(json.loads(r_in.stdout)["count"], 1)

            # Session heartbeat, overview, control action, and ack
            hb = req("/api/projects/demo/sessions/heartbeat", {
                "agent": "neon",
                "session_id": "sess-1",
                "state": "blocked",
                "label": "Build Hub",
                "host": "macbook",
                "task": "T3",
                "summary": "Waiting for approval",
                "needs_input": True,
            })
            self.assertEqual(hb["state"], "blocked")
            self.assertTrue(hb["needs_input"])

            ov = req("/api/overview")
            self.assertEqual(ov["counts"]["active_sessions"], 1)
            self.assertEqual(ov["counts"]["blocked_sessions"], 1)
            self.assertEqual(ov["counts"]["needs_input"], 1)
            self.assertGreaterEqual(len(ov["attention"]), 1)
            self.assertIn("unread_messages", ov)
            self.assertIsInstance(ov["unread_messages"], list)

            ctrl = req("/api/projects/demo/sessions/sess-1/control", {
                "agent": "deepak",
                "action": "resume",
                "note": "Approved, go ahead.",
            })
            self.assertEqual(ctrl["state"], "working")
            self.assertFalse(ctrl["needs_input"])
            self.assertEqual(ctrl["pending_action"], "resume")
            self.assertIn("message_id", ctrl)

            ack = req("/api/projects/demo/sessions/heartbeat", {
                "agent": "neon",
                "session_id": "sess-1",
                "state": "working",
                "ack_action": True,
            })
            self.assertEqual(ack["acked_action"], "resume")
            self.assertEqual(ack["pending_action"], "")

            # Pairing code -> device key -> access overview -> revoke
            pair = req("/api/pairing-code", {})
            self.assertEqual(len(pair["code"]), 8)
            self.assertIn("agentbus://pair?", pair["pairUrl"])

            reg_req = urllib.request.Request(
                "http://127.0.0.1:18765/api/devices/register",
                data=json.dumps({
                    "id": "android-test-1",
                    "name": "Test Phone",
                    "platform": "android",
                    "version": "1.0",
                    "pairCode": pair["code"],
                }).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(reg_req) as resp:
                reg = json.loads(resp.read().decode())
            dev_key = reg["deviceKey"]
            self.assertTrue(dev_key)

            # Single-use code must fail on reuse
            with self.assertRaises(urllib.error.HTTPError) as reuse_ctx:
                urllib.request.urlopen(reg_req)
            self.assertEqual(reuse_ctx.exception.code, 401)

            # Paired device can read overview, cannot list/manage devices
            dev_ov_req = urllib.request.Request(
                "http://127.0.0.1:18765/api/overview",
                headers={"Authorization": f"Bearer {dev_key}"},
            )
            with urllib.request.urlopen(dev_ov_req) as resp:
                self.assertEqual(json.loads(resp.read().decode())["counts"]["projects"], 1)

            dev_list_req = urllib.request.Request(
                "http://127.0.0.1:18765/api/devices",
                headers={"Authorization": f"Bearer {dev_key}"},
            )
            with self.assertRaises(urllib.error.HTTPError) as dev_ctx:
                urllib.request.urlopen(dev_list_req)
            self.assertEqual(dev_ctx.exception.code, 403)

            # Revoke device -> key stops working
            del_req = urllib.request.Request(
                "http://127.0.0.1:18765/api/devices?id=android-test-1",
                headers={"Authorization": f"Bearer {token}"},
                method="DELETE",
            )
            with urllib.request.urlopen(del_req) as resp:
                self.assertTrue(json.loads(resp.read().decode())["ok"])
            with self.assertRaises(urllib.error.HTTPError) as rev_ctx:
                urllib.request.urlopen(dev_ov_req)
            self.assertEqual(rev_ctx.exception.code, 401)

            # Static login page served at /, authenticated hub after /api/login cookie + CSRF header
            with urllib.request.urlopen("http://127.0.0.1:18765/") as resp:
                html = resp.read().decode()
            self.assertIn("login-form", html)

            login_req = urllib.request.Request(
                "http://127.0.0.1:18765/api/login",
                data=json.dumps({"token": token}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(login_req) as resp:
                set_cookie = resp.headers.get("Set-Cookie", "")
            self.assertIn("HttpOnly", set_cookie)
            cookie_pair = set_cookie.split(";", 1)[0]

            hub_req = urllib.request.Request("http://127.0.0.1:18765/", headers={"Cookie": cookie_pair})
            with urllib.request.urlopen(hub_req) as resp:
                hub_html = resp.read().decode()
            self.assertIn('id="sessions-grid"', hub_html)

            # Cookie mutation without X-Agent-Bus-Hub must be rejected (CSRF check)
            csrf_req = urllib.request.Request(
                "http://127.0.0.1:18765/api/pairing-code",
                data=b"{}",
                headers={"Cookie": cookie_pair, "Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as csrf_ctx:
                urllib.request.urlopen(csrf_req)
            self.assertEqual(csrf_ctx.exception.code, 401)

            # Cookie mutation with X-Agent-Bus-Hub succeeds
            csrf_ok_req = urllib.request.Request(
                "http://127.0.0.1:18765/api/pairing-code",
                data=b"{}",
                headers={"Cookie": cookie_pair, "Content-Type": "application/json", "X-Agent-Bus-Hub": "1"},
                method="POST",
            )
            with urllib.request.urlopen(csrf_ok_req) as resp:
                self.assertEqual(len(json.loads(resp.read().decode())["code"]), 8)

            # Global multi-project MCP stdio session (no AGENT_BUS_PROJECT required)
            mcp_env = {
                **os.environ,
                "AGENT_BUS_BASE_DIR": self.tmp.name,
                "AGENT_NAME": "codex",
                "AGENT_BUS_URL": "http://127.0.0.1:18765",
                "AGENT_BUS_TOKEN": token,
                "AGENT_BUS_NOTIFY": "0",
            }
            mcp_reqs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                    "name": "post_message",
                    "arguments": {"project": "second-proj", "to": "deepak", "subject": "Hi", "body": "Cross-project!"},
                }},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "list_projects", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "get_overview", "arguments": {"viewer": "deepak"}}},
                {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "get_help", "arguments": {"topic": "mentions"}}},
            ]
            mcp_proc = subprocess.run(
                [sys.executable, str(SCRIPT)],
                input="\n".join(json.dumps(r) for r in mcp_reqs) + "\n",
                env=mcp_env, capture_output=True, text=True, check=True,
            )
            mcp_res = {json.loads(line)["id"]: json.loads(line) for line in mcp_proc.stdout.strip().splitlines()}
            tool_names = {t["name"] for t in mcp_res[2]["result"]["tools"]}
            self.assertIn("get_help", tool_names)
            self.assertIn("list_projects", tool_names)
            self.assertIn("get_overview", tool_names)
            self.assertFalse(mcp_res[3]["result"]["isError"])
            help_data = json.loads(mcp_res[6]["result"]["content"][0]["text"])
            self.assertIn("mentions", help_data)
            cli_help = self.run_cli("help", "--topic", "projects")
            self.assertIn("projects", cli_help)
            projs = json.loads(mcp_res[4]["result"]["content"][0]["text"])["projects"]
            self.assertIn("demo", projs)
            self.assertIn("second-proj", projs)
            mcp_ov = json.loads(mcp_res[5]["result"]["content"][0]["text"])
            self.assertEqual(mcp_ov["counts"]["projects"], 2)
            # Auto-presence should include codex even without heartbeat_session
            connected_names = {a["agent"] for a in mcp_ov.get("connected_agents", [])}
            self.assertIn("codex", connected_names)
            self.assertIn("neon", connected_names)
            self.assertIn("dot", connected_names)

            # @mention auto-routing & direct agent-to-agent inbox delivery
            dm = req("/api/projects/demo/messages", {
                "agent": "neon",
                "to": "all",
                "thread_id": "mentions-t",
                "kind": "question",
                "subject": "Mention test",
                "body": "Hey @codex can you verify this?",
            })
            self.assertEqual(dm["to"], "codex")
            self.assertEqual(dm["mentions"], ["codex"])

            # Explicit to='claude' with @codex mention in body must reach codex too
            req("/api/projects/demo/messages", {
                "agent": "neon",
                "to": "claude",
                "thread_id": "mentions-t",
                "kind": "note",
                "subject": "CC test",
                "body": "Primary @claude, please loop in @codex as well.",
            })
            codex_in = subprocess.run(
                [sys.executable, str(SCRIPT), "--cli", "--project", "demo", "inbox", "--agent", "codex"],
                env=remote_env, capture_output=True, text=True, check=True,
            )
            codex_subjects = [m["subject"] for m in json.loads(codex_in.stdout)["messages"]]
            self.assertIn("Mention test", codex_subjects)
            self.assertIn("CC test", codex_subjects)
        finally:
            srv.terminate()
            srv.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
