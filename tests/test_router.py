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

    def test_host_catalog_project_registration_teams_membership_and_titles(self):
        # 1. Enroll wildcard Mac workers for claude, codex, neon
        worker_keys = {}
        for agent in ("claude", "codex", "neon"):
            reg = dict(
                self.reg,
                instance_id=f"{agent}-wild",
                agent=agent,
                projects=["*"],
                conversations=[],
                project_defaults={"*": f"{agent}-default"},
            )
            worker_keys[agent] = self.req("instances/register", reg)["credential"]
            self.req(f"instances/{agent}-wild/heartbeat", {"state": "idle"}, worker_keys[agent])

        # 2. Enroll Mac host & sync discovered catalog
        host_res = self.req(
            "hosts/register",
            {"host_id": "mac1", "label": "Deepak Mac", "max_mode": "read_only"},
        )
        host_key = host_res["credential"]
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.req("hosts/mac1/catalog", {"projects": []}, "wrong-key")
        self.assertEqual(err.exception.code, 401)
        self.req(
            "hosts/mac1/catalog",
            {
                "label": "Deepak Mac",
                "max_mode": "read_only",
                "projects": [
                    {
                        "slug": "timesarrow",
                        "name": "TimesArrow",
                        "available": True,
                        "max_mode": "read_only",
                        "indicators": {"has_git": True, "has_memory_bank": True},
                    }
                ],
            },
            host_key,
        )

        # Undiscovered workspace slug must be rejected
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.req("projects/register", {"kind": "workspace", "slug": "secret-dir"})
        self.assertEqual(err.exception.code, 400)

        # Agent tokens cannot register or modify projects
        agent_tok = self.req("agent-tokens", {"agent": "claude"})["agentToken"]
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.req("projects/register", {"kind": "workspace", "slug": "timesarrow"}, agent_tok)
        self.assertEqual(err.exception.code, 403)

        # 3. Register TimesArrow with default team [claude, codex]
        proj = self.req(
            "projects/register",
            {
                "kind": "workspace",
                "slug": "timesarrow",
                "default_team": ["claude", "codex"],
            },
        )
        self.assertEqual(proj["title"], "TimesArrow")
        self.assertEqual(proj["default_team"], ["claude", "codex"])
        self.assertEqual(proj["workspace_auth"], {"claude": "read_only", "codex": "read_only"})
        self.assertTrue(proj["available"])

        cat = self.req("catalog")
        self.assertTrue(cat["discovered"][0]["registered"])
        self.assertEqual(cat["projects"][0]["slug"], "timesarrow")

        # 4. Create titled thread (inherits project team) + custom empty thread + custom pinned thread
        t_inherit = self.req("projects/timesarrow/threads", {"title": "Section 10 review"})
        tid_inh = t_inherit["thread_id"]
        self.assertEqual(t_inherit["policy"]["title"], "Section 10 review")
        self.assertEqual(t_inherit["policy"]["membership"], "inherit")

        t_empty = self.req(
            "projects/timesarrow/threads",
            {"title": "Quiet notes", "membership": "custom", "participants": []},
        )
        tid_empty = t_empty["thread_id"]

        t_custom = self.req(
            "projects/timesarrow/threads",
            {"title": "Claude only", "membership": "custom", "participants": ["claude"]},
        )
        tid_custom = t_custom["thread_id"]

        # Board lists newly seeded empty threads with titles & effective participants
        board0 = self.req("projects/timesarrow/board")
        by_tid = {t["thread_id"]: t for t in board0["threads"]}
        self.assertEqual(by_tid[tid_inh]["title"], "Section 10 review")
        self.assertEqual(by_tid[tid_inh]["effective_participants"], ["claude", "codex"])
        self.assertEqual(by_tid[tid_empty]["effective_participants"], [])
        self.assertEqual(by_tid[tid_custom]["effective_participants"], ["claude"])

        # Empty custom team must NOT invite any agent
        self.req(
            "projects/timesarrow/messages",
            {"thread_id": tid_empty, "agent": "deepak", "to": "all", "subject": "hi", "body": "nobody here"},
        )
        self.assertIsNone(self.router.claim("claude-wild"))
        self.assertIsNone(self.router.claim("codex-wild"))
        self.assertIsNone(self.router.claim("neon-wild"))

        # 5. Propagate project team update: add neon, revoke claude's workspace read access
        self.req(
            "projects/timesarrow",
            {
                "default_team": ["claude", "codex", "neon"],
                "workspace_auth": {"claude": "chat_only", "codex": "read_only", "neon": "read_only"},
            },
            method="PATCH",
        )

        # Inherit thread automatically picks up neon + carries live workspace_access on SSE claim
        self.req(
            "projects/timesarrow/messages",
            {"thread_id": tid_inh, "agent": "deepak", "to": "all", "subject": "s10", "body": "review s10"},
        )
        ev_neon = self.router.claim("neon-wild")
        ev_claude = self.router.claim("claude-wild")
        ev_codex = self.router.claim("codex-wild")
        self.assertIsNotNone(ev_neon)
        self.assertEqual(ev_neon["workspace_access"], "read_only")
        self.assertEqual(ev_claude["workspace_access"], "chat_only")
        self.assertEqual(ev_codex["workspace_access"], "read_only")

        # Release claims so we can test custom thread isolation & revocation
        for agent, ev in (("neon", ev_neon), ("claude", ev_claude), ("codex", ev_codex)):
            self.router.ack(ev["delivery_id"], worker_keys[agent], {"lease_id": ev["lease_id"], "state": "failed"})

        # Custom thread keeps ONLY claude (neon NOT added), and still enforces claude's revoked chat_only!
        self.req(
            "projects/timesarrow/messages",
            {"thread_id": tid_custom, "agent": "deepak", "to": "all", "subject": "c", "body": "check"},
        )
        self.assertIsNone(self.router.claim("neon-wild"))
        self.assertIsNone(self.router.claim("codex-wild"))
        ev_c2 = self.router.claim("claude-wild")
        self.assertIsNotNone(ev_c2)
        self.assertEqual(ev_c2["workspace_access"], "chat_only")
        self.router.ack(ev_c2["delivery_id"], worker_keys["claude"], {"lease_id": ev_c2["lease_id"], "state": "failed"})

        # 6. Auto-seeding on first human message in a new thread of a registered project
        self.req(
            "projects/timesarrow/messages",
            {
                "thread_id": "auto-seeded-room",
                "thread_title": "Auto Seeded",
                "agent": "deepak",
                "to": "neon",
                "subject": "hi",
                "body": "hello neon",
            },
        )
        ev_auto = self.router.claim("neon-wild")
        self.assertIsNotNone(ev_auto)
        self.assertEqual(ev_auto["thread_id"], "auto-seeded-room")
        pol_auto = self.req("projects/timesarrow/threads/auto-seeded-room/policy")
        self.assertEqual(pol_auto["membership"], "inherit")
        self.assertEqual(pol_auto["title"], "Auto Seeded")

        # 7. Discussion-only project cannot grant read_only workspace access; unregister leaves files untouched
        disc = self.req("projects/register", {"kind": "discussion", "title": "Physics Ideas"})
        self.assertEqual(disc["slug"], "physics-ideas")
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.req(
                "projects/physics-ideas",
                {"workspace_auth": {"claude": "read_only"}},
                method="PATCH",
            )
        self.assertEqual(err.exception.code, 400)
        rem = self.req("projects/physics-ideas", method="DELETE")
        self.assertTrue(rem["removed"])
        self.assertTrue(rem["files_untouched"])

    def test_t10_review_regressions_host_binding_duplicate_thread_empty_participants_and_unregister_db(self):
        # Enroll two hosts (mac1 and mac2) both advertising `shared-slug`
        h1_key = self.req("hosts/register", {"host_id": "mac1", "label": "Mac 1", "max_mode": "read_only"})["credential"]
        h2_key = self.req("hosts/register", {"host_id": "mac2", "label": "Mac 2", "max_mode": "read_only"})["credential"]
        cat_body = {
            "max_mode": "read_only",
            "projects": [{"slug": "shared-slug", "name": "Shared", "available": True, "max_mode": "read_only", "indicators": {"has_git": True}}],
        }
        self.req("hosts/mac1/catalog", cat_body, h1_key)
        self.req("hosts/mac2/catalog", cat_body, h2_key)

        # Register `shared-slug` bound explicitly to mac1
        self.req(
            "projects/register",
            {"kind": "workspace", "slug": "shared-slug", "host": "mac1", "default_team": ["codex", "claude"]},
        )

        # Enroll codex on mac1 and claude on mac2
        k_mac1 = self.req(
            "instances/register",
            dict(self.reg, instance_id="codex-mac1", agent="codex", host="mac1", projects=["*"], conversations=[], project_defaults={"*": "c1"}),
        )["credential"]
        k_mac2 = self.req(
            "instances/register",
            dict(self.reg, instance_id="claude-mac2", agent="claude", host="mac2", projects=["*"], conversations=[], project_defaults={"*": "c2"}),
        )["credential"]
        self.req("instances/codex-mac1/heartbeat", {"state": "idle"}, k_mac1)
        self.req("instances/claude-mac2/heartbeat", {"state": "idle"}, k_mac2)

        # Finding 4: mac1 worker gets read_only; mac2 worker is downgraded to chat_only
        t_host = self.req("projects/shared-slug/threads", {"title": "Host check"})
        self.req(
            "projects/shared-slug/messages",
            {"thread_id": t_host["thread_id"], "agent": "deepak", "to": "all", "subject": "check", "body": "check"},
        )
        ev_m1 = self.router.claim("codex-mac1")
        ev_m2 = self.router.claim("claude-mac2")
        self.assertEqual(ev_m1["workspace_access"], "read_only")
        self.assertEqual(ev_m2["workspace_access"], "chat_only")
        self.router.ack(ev_m1["delivery_id"], k_mac1, {"lease_id": ev_m1["lease_id"], "state": "failed"})
        self.router.ack(ev_m2["delivery_id"], k_mac2, {"lease_id": ev_m2["lease_id"], "state": "failed"})

        # Finding 5: Creating a thread with an existing ID fails with 409 and preserves existing policy
        self.req(
            "projects/shared-slug/threads",
            {"thread_id": "paused-room", "title": "Paused", "autonomy": "manual"},
        )
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.req(
                "projects/shared-slug/threads",
                {"thread_id": "paused-room", "title": "Hijacked", "autonomy": "auto"},
            )
        self.assertEqual(err.exception.code, 409)
        pol = self.req("projects/shared-slug/threads/paused-room/policy")
        self.assertEqual(pol["autonomy"], "manual")
        self.assertEqual(pol["title"], "Paused")

        # Also reject create_thread when messages already exist for that thread_id (even without a policy row)
        self.post(thread_id="preexisting-msg-room", to="neon")
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.req("projects/demo/threads", {"thread_id": "preexisting-msg-room", "title": "Dup"})
        self.assertEqual(err.exception.code, 409)

        # Finding 6: Explicitly passing `participants: []` without `membership` means custom empty (no agents)
        t_empty = self.req(
            "projects/shared-slug/threads",
            {"title": "No Agents", "participants": []},
        )
        self.assertEqual(t_empty["policy"]["membership"], "custom")
        self.assertEqual(t_empty["policy"]["participants"], [])
        self.req(
            "projects/shared-slug/messages",
            {"thread_id": t_empty["thread_id"], "agent": "deepak", "to": "all", "subject": "quiet", "body": "quiet"},
        )
        self.assertIsNone(self.router.claim("codex-mac1"))
        self.assertIsNone(self.router.claim("claude-mac2"))

        # Finding 3: Unregistering a zero-message project preserves its VPS database/locks, and unknown slug returns 404
        self.req("projects/register", {"kind": "discussion", "slug": "keep-db", "title": "Keep DB"})
        self.req("projects/keep-db/tool/claim_lock", {"agent": "deepak", "args": {"resource": "paper.tex", "reason": "edit"}})
        rem = self.req("projects/keep-db", method="DELETE")
        self.assertTrue(rem["removed"])
        self.assertTrue((self.base / "keep-db" / "bus.sqlite").is_file())
        board = self.req("projects/keep-db/board")
        self.assertEqual(len(board["active_locks"]), 1)
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.req("projects/keep-db", method="DELETE")
        self.assertEqual(err.exception.code, 404)

    def test_unregister_tombstone_suspends_routing_hides_from_overview_and_allows_reregister(self):
        h1_key = self.req("hosts/register", {"host_id": "mac1", "label": "Mac 1", "max_mode": "read_only"})["credential"]
        self.req(
            "hosts/mac1/catalog",
            {
                "max_mode": "read_only",
                "projects": [
                    {"slug": "tomb-proj", "name": "Tomb Proj", "available": True, "max_mode": "read_only", "indicators": {"has_git": True}}
                ],
            },
            h1_key,
        )
        w_key = self.req(
            "instances/register",
            dict(self.reg, instance_id="codex-tomb", agent="codex", host="mac1", projects=["*"], conversations=[], project_defaults={"*": "ct"}),
        )["credential"]
        self.req("instances/codex-tomb/heartbeat", {"state": "idle"}, w_key)

        # Register, create both custom and all rooms, restrict codex to chat_only
        self.req(
            "projects/register",
            {
                "kind": "workspace",
                "slug": "tomb-proj",
                "host": "mac1",
                "default_team": ["codex"],
                "workspace_auth": {"codex": "chat_only"},
            },
        )
        t_custom = self.req("projects/tomb-proj/threads", {"title": "Custom", "membership": "custom", "participants": ["codex"]})
        t_all = self.req("projects/tomb-proj/threads", {"title": "All", "membership": "all"})

        # Verify project appears in overview before unregister
        ov_before = self.req("overview")
        self.assertIn("tomb-proj", [p["slug"] for p in ov_before["projects"]])

        # Unregister project -> tombstoned
        rem = self.req("projects/tomb-proj", method="DELETE")
        self.assertTrue(rem["removed"])
        self.assertTrue((self.base / "tomb-proj" / "bus.sqlite").is_file())

        # Finding 3: Must NOT reappear in overview as a legacy unregistered project
        ov_after = self.req("overview")
        self.assertNotIn("tomb-proj", [p["slug"] for p in ov_after["projects"]])

        # Finding 2: Routing suspended even on custom/all rooms, and workspace_access stays chat_only (never None fallback!)
        self.req(
            "projects/tomb-proj/messages",
            {"thread_id": t_custom["thread_id"], "agent": "deepak", "to": "codex", "subject": "x", "body": "after remove"},
        )
        self.req(
            "projects/tomb-proj/messages",
            {"thread_id": t_all["thread_id"], "agent": "deepak", "to": "all", "subject": "y", "body": "after remove"},
        )
        self.assertIsNone(self.router.claim("codex-tomb"))
        with self.router.db(write=False) as c:
            self.assertEqual(self.router._workspace_access_for(c, "tomb-proj", "codex", "mac1"), "chat_only")

        # Catalog marks it unregistered so user can cleanly re-register later
        cat = self.req("catalog")
        disc = next(d for d in cat["discovered"] if d["slug"] == "tomb-proj")
        self.assertFalse(disc["registered"])

        # Repeated registration reactivates cleanly with fresh team/auth
        rereg = self.req(
            "projects/register",
            {"kind": "workspace", "slug": "tomb-proj", "host": "mac1", "default_team": ["codex"]},
        )
        self.assertEqual(rereg["workspace_auth"], {"codex": "read_only"})
        ov_rereg = self.req("overview")
        self.assertIn("tomb-proj", [p["slug"] for p in ov_rereg["projects"]])
        self.req(
            "projects/tomb-proj/messages",
            {"thread_id": t_custom["thread_id"], "agent": "deepak", "to": "codex", "subject": "z", "body": "back online"},
        )
        ev = self.router.claim("codex-tomb")
        self.assertIsNotNone(ev)
        self.assertEqual(ev["workspace_access"], "read_only")

    def test_read_write_grant_retract_and_host_ceiling_clamp(self):
        h_key = self.req("hosts/register", {"host_id": "mac1", "label": "Mac", "max_mode": "read_write"})["credential"]
        self.req(
            "hosts/mac1/catalog",
            {
                "max_mode": "read_write",
                "projects": [
                    {"slug": "lab", "name": "Lab", "available": True, "max_mode": "read_write", "indicators": {"has_git": True}}
                ],
            },
            h_key,
        )
        w_key = self.req(
            "instances/register",
            dict(self.reg, instance_id="claude-rw", agent="claude", host="mac1", projects=["*"], conversations=[], project_defaults={"*": "rw"}),
        )["credential"]
        self.req("instances/claude-rw/heartbeat", {"state": "idle"}, w_key)

        # Newly registered project defaults safely to read_only even when host ceiling is read_write
        reg = self.req("projects/register", {"kind": "workspace", "slug": "lab", "host": "mac1", "default_team": ["claude"]})
        self.assertEqual(reg["workspace_auth"], {"claude": "read_only"})

        # Grant read_write via PATCH -> SSE activation receives read_write
        self.req("projects/lab", {"workspace_auth": {"claude": "read_write"}}, method="PATCH")
        t = self.req("projects/lab/threads", {"title": "Edits"})
        self.req("projects/lab/messages", {"thread_id": t["thread_id"], "agent": "deepak", "to": "claude", "subject": "e", "body": "edit"})
        ev1 = self.router.claim("claude-rw")
        self.assertEqual(ev1["workspace_access"], "read_write")
        self.router.ack(ev1["delivery_id"], w_key, {"lease_id": ev1["lease_id"], "state": "failed"})

        # Retract to read_only via PATCH -> SSE activation receives read_only
        self.req("projects/lab", {"workspace_auth": {"claude": "read_only"}}, method="PATCH")
        self.req("projects/lab/messages", {"thread_id": t["thread_id"], "agent": "deepak", "to": "claude", "subject": "r", "body": "read"})
        ev2 = self.router.claim("claude-rw")
        self.assertEqual(ev2["workspace_access"], "read_only")
        self.router.ack(ev2["delivery_id"], w_key, {"lease_id": ev2["lease_id"], "state": "failed"})

        # Lower host ceiling back to read_only -> even if project had read_write, router clamps to read_only
        self.req("projects/lab", {"workspace_auth": {"claude": "read_write"}}, method="PATCH")
        self.req(
            "hosts/mac1/catalog",
            {
                "max_mode": "read_only",
                "projects": [
                    {"slug": "lab", "name": "Lab", "available": True, "max_mode": "read_only", "indicators": {"has_git": True}}
                ],
            },
            h_key,
        )
        self.req("projects/lab/messages", {"thread_id": t["thread_id"], "agent": "deepak", "to": "claude", "subject": "c", "body": "clamped"})
        ev3 = self.router.claim("claude-rw")
        self.assertEqual(ev3["workspace_access"], "read_only")

    def test_legacy_project_exposes_discovered_workspace_metadata(self):
        self.post(body="hello")
        h_key = self.req("hosts/register", {"host_id": "mac1", "label": "Mac", "max_mode": "read_write"})["credential"]
        self.req(
            "hosts/mac1/catalog",
            {
                "max_mode": "read_write",
                "projects": [
                    {"slug": "demo", "name": "Demo", "available": True, "max_mode": "read_write", "indicators": {"has_git": True}}
                ],
            },
            h_key,
        )
        # demo is unregistered (legacy) but matches host_catalog -> overview & board expose workspace metadata
        ov = self.req("overview")
        demo_ov = next(p for p in ov["projects"] if p["slug"] == "demo")
        self.assertFalse(demo_ov["registered"])
        self.assertEqual(demo_ov["kind"], "workspace")
        self.assertEqual(demo_ov["host"], "mac1")
        self.assertEqual(demo_ov["max_mode"], "read_write")
        self.assertTrue(demo_ov["available"])

        board = self.req("projects/demo/board")
        pm = board["project_meta"]
        self.assertIsNotNone(pm)
        self.assertFalse(pm["registered"])
        self.assertEqual(pm["host"], "mac1")
        self.assertEqual(pm["max_mode"], "read_write")

    def test_queued_messages_cannot_acquire_elevated_permissions(self):
        h_key = self.req("hosts/register", {"host_id": "mac1", "label": "Mac", "max_mode": "read_write"})["credential"]
        self.req(
            "hosts/mac1/catalog",
            {
                "max_mode": "read_write",
                "projects": [
                    {"slug": "esc-lab", "name": "Esc Lab", "available": True, "max_mode": "read_write", "indicators": {"has_git": True}},
                    {"slug": "leg-lab", "name": "Leg Lab", "available": True, "max_mode": "read_write", "indicators": {"has_git": True}},
                ],
            },
            h_key,
        )
        w_key = self.req(
            "instances/register",
            dict(self.reg, instance_id="codex-esc", agent="codex", host="mac1", projects=["*"], conversations=[], project_defaults={"*": "ce"}),
        )["credential"]

        # Case A: Message queued while chat_only, then elevated via PATCH to read_write -> still chat_only
        self.req(
            "projects/register",
            {"kind": "workspace", "slug": "esc-lab", "host": "mac1", "default_team": ["codex"], "workspace_auth": {"codex": "chat_only"}},
        )
        t = self.req("projects/esc-lab/threads", {"title": "Esc"})
        self.req("instances/codex-esc/heartbeat", {"state": "offline"}, w_key)
        self.req("projects/esc-lab/messages", {"thread_id": t["thread_id"], "agent": "deepak", "to": "codex", "subject": "old", "body": "old chat-only"})
        self.req("projects/esc-lab", {"workspace_auth": {"codex": "read_write"}}, method="PATCH")
        self.req("instances/codex-esc/heartbeat", {"state": "idle"}, w_key)
        ev_old = self.router.claim("codex-esc")
        self.assertIsNotNone(ev_old)
        self.assertEqual(ev_old["workspace_access"], "chat_only")
        self.router.ack(ev_old["delivery_id"], w_key, {"lease_id": ev_old["lease_id"], "state": "failed"})

        # New message sent AFTER elevation gets read_write
        self.req("projects/esc-lab/messages", {"thread_id": t["thread_id"], "agent": "deepak", "to": "codex", "subject": "new", "body": "new rw"})
        ev_new = self.router.claim("codex-esc")
        self.assertEqual(ev_new["workspace_access"], "read_write")
        self.router.ack(ev_new["delivery_id"], w_key, {"lease_id": ev_new["lease_id"], "state": "failed"})

        # Case B: Message queued while read_write, then project unregistered & re-registered with read_write -> clamped to chat_only
        self.req("instances/codex-esc/heartbeat", {"state": "offline"}, w_key)
        self.req("projects/esc-lab/messages", {"thread_id": t["thread_id"], "agent": "deepak", "to": "codex", "subject": "pre-rm", "body": "pre remove"})
        self.req("projects/esc-lab", method="DELETE")
        self.req(
            "projects/register",
            {"kind": "workspace", "slug": "esc-lab", "host": "mac1", "default_team": ["codex"], "workspace_auth": {"codex": "read_write"}},
        )
        self.req("instances/codex-esc/heartbeat", {"state": "idle"}, w_key)
        ev_rereg = self.router.claim("codex-esc")
        self.assertIsNotNone(ev_rereg)
        self.assertEqual(ev_rereg["workspace_access"], "chat_only")
        self.router.ack(ev_rereg["delivery_id"], w_key, {"lease_id": ev_rereg["lease_id"], "state": "failed"})

        # Case C: Message queued while read_write, revoked to chat_only, then regranted read_write before claim -> chat_only
        self.req("instances/codex-esc/heartbeat", {"state": "offline"}, w_key)
        self.req("projects/esc-lab/messages", {"thread_id": t["thread_id"], "agent": "deepak", "to": "codex", "subject": "rev-re", "body": "revoked while queued"})
        self.req("projects/esc-lab", {"workspace_auth": {"codex": "chat_only"}}, method="PATCH")
        self.req("projects/esc-lab", {"workspace_auth": {"codex": "read_write"}}, method="PATCH")
        self.req("instances/codex-esc/heartbeat", {"state": "idle"}, w_key)
        ev_rr = self.router.claim("codex-esc")
        self.assertIsNotNone(ev_rr)
        self.assertEqual(ev_rr["workspace_access"], "chat_only")
        self.router.ack(ev_rr["delivery_id"], w_key, {"lease_id": ev_rr["lease_id"], "state": "failed"})

        # Case D: Unregistered legacy project queues message, then registers with read_write -> clamped to chat_only
        self.req("projects/leg-lab/threads/r1/policy", {"autonomy": "auto", "participants": ["codex"]}, method="PATCH")
        self.req("instances/codex-esc/heartbeat", {"state": "offline"}, w_key)
        self.req("projects/leg-lab/messages", {"thread_id": "r1", "agent": "deepak", "to": "codex", "subject": "leg", "body": "legacy queued"})
        self.req(
            "projects/register",
            {"kind": "workspace", "slug": "leg-lab", "host": "mac1", "default_team": ["codex"], "workspace_auth": {"codex": "read_write"}},
        )
        self.req("instances/codex-esc/heartbeat", {"state": "idle"}, w_key)
        ev_leg = self.router.claim("codex-esc")
        self.assertIsNotNone(ev_leg)
        self.assertEqual(ev_leg["workspace_access"], "chat_only")

    def test_revoke_cancels_active_delivery_bumps_epoch_and_preserves_empty_team(self):
        h_key = self.req("hosts/register", {"host_id": "mac1", "label": "Mac", "max_mode": "read_write"})["credential"]
        self.req(
            "hosts/mac1/catalog",
            {
                "max_mode": "read_write",
                "projects": [
                    {"slug": "rev-lab", "name": "Rev Lab", "available": True, "max_mode": "read_write", "indicators": {"has_git": True}}
                ],
            },
            h_key,
        )
        w_key = self.req(
            "instances/register",
            dict(self.reg, instance_id="claude-rev", agent="claude", host="mac1", projects=["*"], conversations=[], project_defaults={"*": "cr"}),
        )["credential"]
        self.req("instances/claude-rev/heartbeat", {"state": "idle"}, w_key)

        # Register with intentionally EMPTY default_team, then PATCH ONLY workspace_auth
        reg = self.req(
            "projects/register",
            {"kind": "workspace", "slug": "rev-lab", "host": "mac1", "default_team": [], "workspace_auth": {}},
        )
        self.assertEqual(reg["default_team"], [])
        self.assertEqual(reg["auth_epoch"], 1)

        patched = self.req("projects/rev-lab", {"workspace_auth": {"claude": "read_write"}}, method="PATCH")
        self.assertEqual(patched["default_team"], [])
        self.assertEqual(patched["auth_epoch"], 2)

        # Custom room invites claude even though project default_team is empty
        t = self.req("projects/rev-lab/threads", {"title": "Active", "membership": "custom", "participants": ["claude"]})
        mid = self.req("projects/rev-lab/messages", {"thread_id": t["thread_id"], "agent": "deepak", "to": "claude", "subject": "go", "body": "edit"})["id"]
        ev = self.router.claim("claude-rev")
        self.assertEqual(ev["workspace_access"], "read_write")
        self.assertEqual(ev["workspace_auth_epoch"], 2)
        self.router.ack(ev["delivery_id"], w_key, {"lease_id": ev["lease_id"], "state": "processing"})

        # Revoke write access mid-flight -> active delivery cancelled, heartbeat & SSE notified, late ack rejected
        rev = self.req("projects/rev-lab", {"workspace_auth": {"claude": "read_only"}}, method="PATCH")
        self.assertEqual(rev["auth_epoch"], 3)
        cancels = self.router.pop_cancellations("claude-rev")
        self.assertEqual([c["delivery_id"] for c in cancels], [ev["delivery_id"]])

        hb = self.req("instances/claude-rev/heartbeat", {"state": "busy", "active_deliveries": [ev["delivery_id"]]}, w_key)
        self.assertEqual([c["delivery_id"] for c in hb.get("cancelled_deliveries", [])], [ev["delivery_id"]])

        reply_id = self.req(
            "projects/rev-lab/messages",
            {"thread_id": t["thread_id"], "agent": "claude", "to": "deepak", "kind": "result", "subject": "late", "body": "late", "refs": [f"a2a:reply:{mid}"]},
        )["id"]
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.req(
                f"deliveries/{ev['delivery_id']}/ack",
                {"lease_id": ev["lease_id"], "state": "replied", "reply_message_id": reply_id},
                w_key,
            )
        self.assertEqual(err.exception.code, 409)

        # Regrant read_write -> epoch increments again (3 -> 4), forcing session reset
        regrant = self.req("projects/rev-lab", {"workspace_auth": {"claude": "read_write"}}, method="PATCH")
        self.assertEqual(regrant["auth_epoch"], 4)

        # Lower host ceiling to read_only -> effective_workspace_auth reports read_only accurately, and title PATCH still works
        self.req(
            "hosts/mac1/catalog",
            {
                "max_mode": "read_only",
                "projects": [
                    {"slug": "rev-lab", "name": "Rev Lab", "available": True, "max_mode": "read_only", "indicators": {"has_git": True}}
                ],
            },
            h_key,
        )
        renamed = self.req("projects/rev-lab", {"title": "Rev Lab Renamed"}, method="PATCH")
        self.assertEqual(renamed["title"], "Rev Lab Renamed")
        self.assertEqual(renamed["effective_workspace_auth"]["claude"], "read_only")

    def test_concurrent_writers_serialized_project_wide(self):
        h_key = self.req("hosts/register", {"host_id": "mac1", "label": "Mac", "max_mode": "read_write"})["credential"]
        self.req(
            "hosts/mac1/catalog",
            {
                "max_mode": "read_write",
                "projects": [
                    {"slug": "conc-lab", "name": "Conc Lab", "available": True, "max_mode": "read_write", "indicators": {"has_git": True}}
                ],
            },
            h_key,
        )
        k_claude = self.req(
            "instances/register",
            dict(self.reg, instance_id="claude-c", agent="claude", host="mac1", projects=["*"], conversations=[], project_defaults={"*": "cc"}),
        )["credential"]
        k_codex = self.req(
            "instances/register",
            dict(self.reg, instance_id="codex-c", agent="codex", host="mac1", projects=["*"], conversations=[], project_defaults={"*": "cx"}),
        )["credential"]
        self.req("instances/claude-c/heartbeat", {"state": "idle"}, k_claude)
        self.req("instances/codex-c/heartbeat", {"state": "idle"}, k_codex)

        self.req(
            "projects/register",
            {
                "kind": "workspace",
                "slug": "conc-lab",
                "host": "mac1",
                "default_team": ["claude", "codex"],
                "workspace_auth": {"claude": "read_write", "codex": "read_write"},
            },
        )
        t1 = self.req("projects/conc-lab/threads", {"title": "Room 1"})
        t2 = self.req("projects/conc-lab/threads", {"title": "Room 2"})
        self.req("projects/conc-lab/messages", {"thread_id": t1["thread_id"], "agent": "deepak", "to": "claude", "subject": "w1", "body": "write 1"})
        self.req("projects/conc-lab/messages", {"thread_id": t2["thread_id"], "agent": "deepak", "to": "codex", "subject": "w2", "body": "write 2"})

        ev1 = self.router.claim("claude-c")
        self.assertIsNotNone(ev1)
        self.assertEqual(ev1["workspace_access"], "read_write")

        # While claude holds a read_write lease on conc-lab, codex cannot claim read_write even in a different room
        self.assertIsNone(self.router.claim("codex-c"))

        # Once claude finishes, codex can immediately claim its read_write turn
        self.router.ack(ev1["delivery_id"], k_claude, {"lease_id": ev1["lease_id"], "state": "failed"})
        ev2 = self.router.claim("codex-c")
        self.assertIsNotNone(ev2)
        self.assertEqual(ev2["workspace_access"], "read_write")

    def test_heartbeat_telemetry_activity_and_overview(self):
        # Record dotmail cooldown file (content-free timestamp only)
        dm_dir = self.base / "dotmail"
        dm_dir.mkdir(parents=True, exist_ok=True)
        (dm_dir / "wake-state.json").write_text(json.dumps({"last_sent": time.time() - 60}))

        k_dot = self.req(
            "instances/register",
            dict(
                self.reg,
                instance_id="dot1",
                agent="dot",
                host="cloud",
                location="cloud",
                projects=["demo"],
                capabilities={"wake_mode": "email"},
            ),
        )["credential"]
        self.req("instances/dot1/heartbeat", {"state": "idle"}, k_dot)

        self.req(
            "instances/neon1/heartbeat",
            {
                "state": "busy",
                "activity": {
                    "project": "demo",
                    "thread_id": "room",
                    "message_id": 42,
                    "sender": "deepak",
                    "workspace_access": "read_only",
                    "model": "gemini-helium",
                    "effort": "medium",
                    "started_at": time.time() - 5,
                    "phase": "running",
                    "secret_token": "should-be-dropped",
                },
                "last_turn": {
                    "project": "demo",
                    "thread_id": "room",
                    "message_id": 41,
                    "model": "gemini-helium",
                    "duration_sec": 3.25,
                    "status": "ok",
                    "finished_at": time.time() - 10,
                    "usage": {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150, "cost_usd": 0.0123},
                },
                "telemetry": {
                    "models": ["m1", "m2", "m1"],
                    "default_model": "m1",
                    "models_source": "agy_cli",
                    "plan": "pro",
                    "ordinary_usage_allowed": True,
                    "credits_balance": "0",
                    "quotas": [{"label": "5h window", "window_mins": 300, "used_percent": 125.0, "resets_at": time.time() + 3600}],
                    "quota_source": "agy_usage",
                    "accountId": "should-be-dropped",
                },
            },
            self.key,
        )
        # Queue a message for dot so queued_by_agent reflects it
        self.post(to="dot", body="ping dot")
        self.router.sync("demo")

        ov = self.req("overview")
        neon = next(i for i in ov["instances"] if i["instance_id"] == "neon1")
        self.assertEqual(neon["state"], "busy")
        self.assertEqual(neon["activity"]["message_id"], 42)
        self.assertNotIn("secret_token", neon["activity"])
        self.assertEqual(neon["last_turn"]["usage"]["total_tokens"], 150)
        self.assertEqual(neon["telemetry"]["models"], ["m1", "m2"])
        self.assertEqual(neon["telemetry"]["quotas"][0]["used_percent"], 100.0)
        self.assertNotIn("accountId", neon["telemetry"])
        self.assertEqual(ov["queued_by_agent"].get("dot"), 1)

        dot = next(i for i in ov["instances"] if i["instance_id"] == "dot1")
        self.assertEqual(dot["telemetry"]["quotas"][0]["label"], "Email wake cooldown")
        self.assertEqual(dot["telemetry"]["quotas"][0]["status"], "cooldown")

        # Transitioning to idle without explicit activity clears stale activity
        self.req("instances/neon1/heartbeat", {"state": "idle"}, self.key)
        ov2 = self.req("overview")
        neon2 = next(i for i in ov2["instances"] if i["instance_id"] == "neon1")
        self.assertIsNone(neon2.get("activity"))
        # Partial telemetry updates preserve previously reported models
        self.assertEqual(neon2["telemetry"]["models"], ["m1", "m2"])

    def test_host_app_chats_sync_command_queue_and_auth(self):
        import threading

        h_key = self.req("hosts/register", {"host_id": "mac-apps", "label": "Mac Apps", "max_mode": "read_only"})["credential"]
        sync_res = self.req(
            "hosts/mac-apps/app-chats",
            {
                "status": {
                    "codex": {"available": True, "count": 1, "error": ""},
                    "agy-desktop": {"available": False, "count": 0, "error": "hook not refreshed"},
                },
                "chats": [
                    {
                        "app": "codex",
                        "id": "thr-1",
                        "title": "Test chat",
                        "preview": "hello",
                        "model": "gpt-6.3-astra",
                        "status": "idle",
                        "updated_at": time.time(),
                        "secret_leak": "drop-me",
                    }
                ],
            },
            h_key,
        )
        self.assertTrue(sync_res["ok"])
        self.assertEqual(sync_res["count"], 1)

        listing = self.req("app-chats")
        host_entry = next(h for h in listing["hosts"] if h["host_id"] == "mac-apps")
        self.assertEqual(host_entry["chats"][0]["id"], "thr-1")
        self.assertNotIn("secret_leak", host_entry["chats"][0])

        # Agent tokens must not access app-chats or enqueue host commands
        ag_tok = self.req("agent-tokens", {"agent": "claude", "name": "test"})["agentToken"]
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.req("app-chats", key=ag_tok)
        self.assertEqual(err.exception.code, 403)
        with self.assertRaises(urllib.error.HTTPError) as err2:
            self.req("hosts/mac-apps/app-chats/action", {"app": "codex", "action": "start", "prompt": "hi"}, key=ag_tok)
        self.assertEqual(err2.exception.code, 403)

        # Host command roundtrip + read_write clamped to host max_mode (read_only)
        captured = {}

        def fake_host():
            cmd = self.req("hosts/mac-apps/commands/next?wait=5", key=h_key)["command"]
            captured["cmd"] = cmd
            if cmd:
                self.req(
                    f"hosts/mac-apps/commands/{cmd['id']}/result",
                    {"ok": True, "result": {"id": "thr-new", "reply": "done!"}},
                    key=h_key,
                )

        t = threading.Thread(target=fake_host)
        t.start()
        res = self.req(
            "hosts/mac-apps/app-chats/action",
            {"app": "codex", "action": "start", "prompt": "run check", "mode": "read_write"},
        )
        t.join(timeout=5)
        self.assertEqual(res["state"], "done")
        self.assertEqual(res["result"]["reply"], "done!")
        self.assertEqual(captured["cmd"]["payload"]["mode"], "read_only")
