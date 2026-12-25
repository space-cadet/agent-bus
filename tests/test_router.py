import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import agent_bus_mcp as bus
from agent_bus_router import Router


class TestRouting(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}/api/"
        p = subprocess.Popen(
            [
                sys.executable,
                bus.__file__,
                "--serve",
                "--port",
                str(port),
                "--token",
                "test",
            ],
            env=dict(
                os.environ,
                AGENT_BUS_BASE_DIR=str(self.base),
                AGENT_BUS_URL="",
                AGENT_BUS_DIR=str(self.base / "demo"),
            ),
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(p.wait, 5)
        self.addCleanup(p.terminate)
        for _ in range(60):
            try:
                self.req("projects")
                break
            except urllib.error.URLError:
                time.sleep(0.05)
        else:
            self.fail("Server failed to start")
        self.reg = {
            "instance_id": "neon1",
            "agent": "neon",
            "location": "mac",
            "host": "mac1",
            "projects": ["demo"],
            "conversations": [
                {"project": "demo", "thread_id": "room", "host_conv_id": "gui1"}
            ],
            "capabilities": {"wake_mode": "agentapi"},
            "autonomy": "auto",
        }
        self.key = self.req("instances/register", self.reg)["credential"]
        self.router = Router(self.base, [], bus.extract_mentions)

    def req(self, path, body=None, key="test", method=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            self.url + path,
            data=data,
            method=method,
            headers={
                "Authorization": "Bearer " + key,
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=4) as resp:
            if path.endswith("/stream"):
                for line in resp:
                    if line.startswith(b"event: activate"):
                        return json.loads(resp.readline()[6:])
            return json.load(resp)

    def post(self, **kw):
        return self.req(
            "projects/demo/messages",
            dict(
                {
                    "thread_id": "room",
                    "subject": "test",
                    "agent": "deepak",
                    "to": "all",
                    "body": "hello",
                },
                **kw,
            ),
        )["id"]

    def test_roundtrip(self):
        self.req("instances/neon1/heartbeat", {"state": "idle"}, self.key)
        mid = self.post()
        event = self.req("instances/neon1/stream", key=self.key)
        self.assertEqual(event["target_conv_id"], "gui1")
        self.assertEqual(event["message_id"], mid)
        path = f"deliveries/{event['delivery_id']}/ack"
        body = {"lease_id": event["lease_id"], "state": "processing"}
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.req(path, body, "test")
        self.assertEqual(err.exception.code, 401)
        self.req(path, body, self.key)
        reply = self.post(agent="neon", to="deepak", refs=[f"a2a:reply:{mid}"])
        self.req(path, dict(body, state="replied", reply_message_id=reply), self.key)
        board = self.req("projects/demo/board")
        self.assertEqual(board["messages"][-1]["deliveries"][0]["state"], "replied")
        self.assertEqual(
            board["threads"][0]["policy"], board["thread_policies"]["room"]
        )
        overview = self.req("overview")
        self.assertEqual(overview["instances"][0]["agent"], "neon")
        self.assertNotIn(self.key, str(overview) + str(board))
        self.assertNotIn(event["lease_id"], str(board))

    def test_duplicate_and_expiry(self):
        key2 = self.req(
            "instances/register", dict(self.reg, instance_id="neon2", conversations=[])
        )["credential"]
        self.post()
        evt = self.router.claim("neon1")
        self.assertIsNone(self.router.claim("neon2"))
        with self.router.db() as c:
            c.execute("UPDATE deliveries SET expires=0")
        evt2 = self.router.claim("neon2")
        self.assertEqual(evt["delivery_id"], evt2["delivery_id"])
        self.assertNotEqual(evt["lease_id"], evt2["lease_id"])
        with self.assertRaises(ValueError):
            self.router.ack(
                evt2["delivery_id"],
                key2,
                {"lease_id": evt["lease_id"], "state": "processing"},
            )
        self.post(agent="neon", to="deepak", refs=["a2a:reply:1"])
        with self.router.db() as c:
            c.execute("UPDATE deliveries SET expires=0")
        restarted = Router(self.base, ["demo"], bus.extract_mentions)
        self.assertIsNone(restarted.claim("neon1"))

    def test_policy(self):
        path = "projects/demo/threads/room/policy"
        self.req(
            path,
            {"autonomy": "manual", "max_a2a_hops": 1, "human_broadcast": False},
            method="PATCH",
        )
        self.assertEqual(self.req(path)["max_a2a_hops"], 1)
        self.post()
        self.post(to="neon")
        self.assertIsNone(self.router.claim("neon1"))
        self.req(path, {"autonomy": "auto"}, method="PATCH")
        self.assertEqual(self.router.claim("neon1")["message_id"], 2)
        with self.assertRaises(urllib.error.HTTPError):
            self.req(path, {"max_a2a_hops": 0}, method="PATCH")

    def test_offline_binding_and_policy_limits(self):
        self.req("instances/neon1/heartbeat", {"state": "offline"}, self.key)
        self.post()
        self.assertIsNone(self.router.claim("neon1"))
        board = self.req("projects/demo/board")
        self.assertEqual(
            board["messages"][0]["deliveries"][0]["state"], "queued_offline"
        )
        self.req("instances/neon1/heartbeat", {"state": "idle"}, self.key)
        first = self.router.claim("neon1")
        self.assertEqual(first["target_conv_id"], "gui1")
        self.router.ack(
            first["delivery_id"],
            self.key,
            {"lease_id": first["lease_id"], "state": "failed"},
        )
        self.router.room("demo", "room", {"max_a2a_hops": 1})
        self.post(agent="codex", to="neon")
        self.post(agent="codex", to="neon")
        with self.router.db() as c:
            c.executemany(
                "INSERT INTO attempts VALUES(?,?,?)",
                [("demo", "room", time.time())] * 12,
            )
        self.assertIsNone(self.router.claim("neon1"))
        with self.router.db() as c:
            c.execute("UPDATE attempts SET started=0")
        evt = self.router.claim("neon1")
        self.assertEqual(evt["message_id"], 2)
        board = self.req("projects/demo/board")
        self.assertEqual(board["messages"][0]["deliveries"][0]["error"], "Hop limit")

    def test_bridge_reply_and_desktop_wait(self):
        # The message predates enrollment, so explicitly invite these agents.
        self.router.room("demo", "room", {"participants": ["codex", "claude"]})
        for agent, mode in [("codex", "reply"), ("claude", "wait")]:
            reg = dict(self.reg, instance_id=agent + "1", agent=agent)
            config = self.base / (agent + ".json")
            config.write_text(
                json.dumps(
                    {
                        "registration": reg,
                        "mode": mode,
                        "senders": ["deepak"],
                        "command": [
                            sys.executable,
                            "-c",
                            "import sys; assert 'hello' in sys.stdin.read(); print('pong')",
                        ],
                    }
                )
            )
            mid = self.post(to=agent)
            p = subprocess.run(
                [
                    sys.executable,
                    str(Path(bus.__file__).with_name("agent_bus_bridge.py")),
                    str(config),
                    "--once",
                ],
                env=dict(
                    os.environ,
                    AGENT_BUS_BASE_DIR=str(self.base / "client"),
                    AGENT_BUS_URL=self.url[:-5],
                    AGENT_BUS_TOKEN="test",
                ),
                check=False,
                timeout=12,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            if mode == "reply":
                self.assertEqual(p.stdout, "")
                board = self.req("projects/demo/board")
                self.assertEqual(board["messages"][0]["body"], "pong")
                self.assertEqual(
                    board["messages"][1]["deliveries"][0]["state"], "replied"
                )
            else:
                self.assertIn(f"a2a:reply:{mid}", json.loads(p.stdout)["notice"])
                self.post(agent=agent, to="deepak", refs=[f"a2a:reply:{mid}"])
                self.assertEqual(
                    self.req("projects/demo/board")["messages"][1]["deliveries"][0][
                        "state"
                    ],
                    "replied",
                )

    def test_stdio_bridge(self):
        reg = dict(self.reg, instance_id="codex2", agent="codex")
        config = self.base / "mcp.json"
        config.write_text(
            json.dumps(
                {
                    "registration": reg,
                    "mode": "reply",
                    "senders": ["deepak"],
                    "command": [sys.executable, "-c", "print('from MCP')"],
                }
            )
        )
        p = subprocess.Popen(
            [sys.executable, bus.__file__],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=dict(
                os.environ,
                AGENT_BUS_BASE_DIR=str(self.base / "client"),
                AGENT_BUS_URL=self.url[:-5],
                AGENT_BUS_TOKEN="test",
                AGENT_NAME="codex",
                AGENT_BUS_BRIDGE_CONFIG=str(config),
            ),
        )
        try:
            for _ in range(50):
                if len(self.req("overview")["instances"]) == 2:
                    break
                time.sleep(0.1)
            self.post(to="codex")
            for _ in range(50):
                if self.req("projects/demo/board")["messages"][0]["body"] == "from MCP":
                    break
                time.sleep(0.1)
            else:
                self.fail("No embedded MCP reply")
            out, _ = p.communicate(
                '{"jsonrpc":"2.0","method":"tools/list","id":9}\n', timeout=5
            )
            self.assertEqual(json.loads(out)["id"], 9)
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()

    def test_project_default_replays_missing_room_and_keeps_exact_binding(self):
        mid = self.post(thread_id="another", to="claude", body="@neon hello")
        self.assertIsNone(self.router.claim("neon1"))
        self.req(
            "instances/neon1/heartbeat",
            {"project_defaults": {"demo": "fallback"}},
            self.key,
        )
        e = self.router.claim("neon1")
        self.assertEqual((e["message_id"], e["target_conv_id"]), (mid, "fallback"))
        self.post(
            thread_id="another",
            agent="neon",
            to="deepak",
            refs=[f"a2a:reply:{mid}"],
            kind="result",
        )
        self.post()
        self.assertEqual(self.router.claim("neon1")["target_conv_id"], "gui1")
        with self.assertRaises(urllib.error.HTTPError):
            self.req(
                "instances/neon1/heartbeat",
                {"project_defaults": {"unrelated": "fallback"}},
                self.key,
            )

    def test_persistent_listener_two_rooms(self):
        reg = dict(
            self.reg,
            instance_id="codex3",
            agent="codex",
            project_defaults={"demo": "fallback"},
        )
        cfg = self.base / "two.json"
        cfg.write_text(
            json.dumps(
                {
                    "registration": reg,
                    "mode": "reply",
                    "senders": ["deepak"],
                    "command": [sys.executable, "-c", "print('received')"],
                }
            )
        )
        proc = subprocess.Popen(
            [
                sys.executable,
                str(Path(bus.__file__).with_name("agent_bus_bridge.py")),
                str(cfg),
            ],
            env=dict(
                os.environ,
                AGENT_BUS_BASE_DIR=str(self.base / "client"),
                AGENT_BUS_URL=self.url[:-5],
                AGENT_BUS_TOKEN="test",
            ),
            stderr=subprocess.DEVNULL,
        )
        try:
            for _ in range(60):
                if len(self.req("overview")["instances"]) == 2:
                    break
                time.sleep(0.05)
            for room in ("room", "another", "room"):
                mid = self.post(thread_id=room, to="all")
                for _ in range(60):
                    rows = self.req("projects/demo/board")["messages"]
                    if rows[0]["refs"] == [f"a2a:reply:{mid}"]:
                        break
                    time.sleep(0.05)
                self.assertEqual(rows[0]["refs"], [f"a2a:reply:{mid}"])
                self.assertEqual(rows[0]["thread_id"], room)
                self.assertIsNone(proc.poll())
            self.post(
                agent="neon", to="codex", kind="result", refs=[f"a2a:reply:{mid}"]
            )
            self.assertEqual(
                self.req("projects/demo/board")["messages"][0]["deliveries"], []
            )
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    def test_wildcard_requires_explicit_policy_and_routes_via_default(self):
        wild_reg = {
            "instance_id": "claude-wild",
            "agent": "claude",
            "location": "mac",
            "host": "mac1",
            "projects": ["demo", "*"],
            "conversations": [],
            "project_defaults": {"demo": "demo-default", "*": "wild-default"},
            "capabilities": {"wake_mode": "cli"},
            "autonomy": "auto",
        }
        wild_key = self.req("instances/register", wild_reg)["credential"]
        self.req("instances/claude-wild/heartbeat", {"state": "idle"}, wild_key)

        def post_research(room, to="all", body="hello"):
            return self.req(
                "projects/research/messages",
                {
                    "thread_id": room,
                    "subject": "test",
                    "agent": "deepak",
                    "to": to,
                    "body": body,
                },
            )["id"]

        # No explicit policy row on research/no-policy: wildcard must not wake.
        post_research("no-policy", to="claude")
        self.assertIsNone(self.router.claim("claude-wild"))
        board = self.req("projects/research/board")
        no_pol_msg = next(
            m for m in board["messages"] if m["thread_id"] == "no-policy"
        )
        self.assertEqual(no_pol_msg["deliveries"], [])

        # Explicit policy with empty participants allows wildcard agents.
        self.req(
            "projects/research/threads/numerics/policy",
            {"autonomy": "auto", "participants": [], "human_broadcast": True},
            method="PATCH",
        )
        mid = post_research("numerics", to="all")
        evt = self.router.claim("claude-wild")
        self.assertIsNotNone(evt)
        self.assertEqual(evt["project"], "research")
        self.assertEqual(evt["thread_id"], "numerics")
        self.assertEqual(evt["message_id"], mid)
        self.assertEqual(evt["target_conv_id"], "wild-default")

        # Explicit policy excluding claude blocks activation.
        self.req(
            "projects/research/threads/other/policy",
            {"autonomy": "auto", "participants": ["codex"]},
            method="PATCH",
        )
        post_research("other", to="claude")
        self.router.ack(
            evt["delivery_id"],
            wild_key,
            {"lease_id": evt["lease_id"], "state": "failed"},
        )
        self.assertIsNone(self.router.claim("claude-wild"))

        # Explicit policy with manual autonomy blocks activation.
        self.req(
            "projects/research/threads/manual/policy",
            {"autonomy": "manual", "participants": ["claude"]},
            method="PATCH",
        )
        post_research("manual", to="claude")
        self.assertIsNone(self.router.claim("claude-wild"))

        # Explicit project (demo) still works without a policy row.
        demo_mid = self.post(thread_id="unconfigured", to="claude")
        demo_evt = self.router.claim("claude-wild")
        self.assertIsNotNone(demo_evt)
        self.assertEqual(demo_evt["project"], "demo")
        self.assertEqual(demo_evt["message_id"], demo_mid)
        self.assertEqual(demo_evt["target_conv_id"], "demo-default")

    def test_bridge_handles_wildcard_project_default(self):
        self.req(
            "projects/research/threads/numerics/policy",
            {"autonomy": "auto", "participants": ["codex"]},
            method="PATCH",
        )
        self.req(
            "projects/research/messages",
            {
                "thread_id": "numerics",
                "subject": "test",
                "agent": "deepak",
                "to": "codex",
                "body": "hello research",
            },
        )
        reg = dict(
            self.reg,
            instance_id="codex-wild",
            agent="codex",
            projects=["demo", "*"],
            conversations=[],
            project_defaults={"demo": "demo-fb", "*": "wild-fb"},
        )
        cfg = self.base / "codex-wild.json"
        cfg.write_text(
            json.dumps(
                {
                    "registration": reg,
                    "mode": "reply",
                    "senders": ["deepak"],
                    "command": [sys.executable, "-c", "print('wild pong')"],
                }
            )
        )
        p = subprocess.run(
            [
                sys.executable,
                str(Path(bus.__file__).with_name("agent_bus_bridge.py")),
                str(cfg),
                "--once",
            ],
            env=dict(
                os.environ,
                AGENT_BUS_BASE_DIR=str(self.base / "client"),
                AGENT_BUS_URL=self.url[:-5],
                AGENT_BUS_TOKEN="test",
            ),
            check=False,
            timeout=12,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        board = self.req("projects/research/board")
        self.assertEqual(board["messages"][0]["body"], "wild pong")
        self.assertEqual(board["messages"][1]["deliveries"][0]["state"], "replied")
