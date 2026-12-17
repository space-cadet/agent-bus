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
        finally:
            srv.terminate()
            srv.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
