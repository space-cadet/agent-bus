import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from email import policy
from email.parser import BytesParser
from pathlib import Path

import agent_bus_dotmail_client as dot_client
import agent_bus_mcp as bus
from agent_bus_dotmail import (
    MIN_INTERVAL,
    SUBJECT,
    maybe_send,
    pending,
    pending_multi,
    validate_instance_scope,
)
from agent_bus_router import Router


class DotmailTests(unittest.TestCase):
    def test_coalesce_restart_rate_limit_and_no_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            sent = []
            def attempt(ids, now):
                return maybe_send(state, ids, "bus@example.com",
                                  "dot@example.org", sent.append, now)
            self.assertFalse(attempt([], 100))
            self.assertTrue(attempt([1, 2, 3], 100))
            self.assertFalse(attempt([4], 101))
            self.assertTrue(attempt([4], 100 + MIN_INTERVAL))
            self.assertEqual(len(sent), 2)
            msg = BytesParser(policy=policy.default).parsebytes(sent[0])
            self.assertEqual(msg["Subject"], SUBJECT)
            self.assertNotIn("delivery", msg.get_content())
            self.assertNotIn("room", msg.get_content())

    def test_failed_send_consumes_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            def fail(_):
                raise OSError("mock")
            with self.assertRaises(OSError):
                maybe_send(state, [1], "bus@example.com", "dot@example.org", fail, 100)
            self.assertFalse(maybe_send(state, [1], "bus@example.com",
                                        "dot@example.org", self.fail, 101))

    def test_explicit_room_sender_and_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "demo").mkdir()
            with sqlite3.connect(base / "demo" / "bus.sqlite") as db:
                db.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY)")
            router = Router(base, ["demo"], lambda _: [])
            router.room("demo", "sample", {"participants": ["dot"], "autonomy": "auto"})
            with router.db() as db:
                for mid, room, sender, hops, state in [
                    (1, "sample", "deepak", 0, "queued_offline"),
                    (2, "sample", "neon", 1, "queued_offline"),
                    (3, "other", "deepak", 0, "queued_offline"),
                    (4, "sample", "deepak", 7, "queued_offline"),
                    (5, "sample", "deepak", 0, "replied"),
                ]:
                    db.execute("INSERT INTO deliveries (project,room,mid,sender,agent,kind,hops,state,updated) VALUES(?,?,?,?,?,?,?,?,?)",
                               ("demo", room, mid, sender, "dot", "question", hops, state, 0))
            self.assertEqual(pending(router, "demo", "sample", "dot", {"deepak"}), [1])
            router.room("demo", "sample", {"autonomy": "manual"})
            self.assertEqual(pending(router, "demo", "sample", "dot", {"deepak"}), [])

    def test_room_aware_multi_room_policy_membership_and_global_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for proj in ("agent-bus", "thermal-intertwiners", "removed-proj"):
                with bus.scoped_context(bus_dir=base / proj):
                    bus.init_db()
            router = Router(base, [], bus.extract_mentions)
            h_key = router.register_host({"host_id": "mac1", "label": "Mac", "max_mode": "read_write"})["credential"]
            router.sync_host_catalog(
                "mac1",
                {
                    "max_mode": "read_write",
                    "projects": [
                        {"slug": "thermal-intertwiners", "name": "Thermal", "available": True, "max_mode": "read_write"},
                        {"slug": "removed-proj", "name": "Removed", "available": True, "max_mode": "read_write"},
                    ],
                },
            )
            router.register_project(
                {
                    "kind": "workspace",
                    "slug": "thermal-intertwiners",
                    "host": "mac1",
                    "default_team": ["claude", "codex", "dot"],
                    "workspace_auth": {"dot": "read_write"},
                }
            )
            router.register_project(
                {
                    "kind": "workspace",
                    "slug": "removed-proj",
                    "host": "mac1",
                    "default_team": ["dot"],
                }
            )
            dot_cred = router.register(
                {
                    "instance_id": "dot@cloud:email-v1",
                    "agent": "dot",
                    "host": "cloud",
                    "location": "cloud",
                    "projects": ["*"],
                    "project_defaults": {"*": "dot-cloud"},
                    "conversations": [
                        {"project": "agent-bus", "thread_id": "emmy-dotmail-test", "host_conv_id": "dot-test"}
                    ],
                    "capabilities": {"wake_mode": "email"},
                    "autonomy": "auto",
                }
            )["credential"]
            cfg = {
                "mode": "room_aware",
                "base": str(base),
                "instance_id": "dot@cloud:email-v1",
                "instance_credential": dot_cred,
                "agent": "dot",
                "owner": "deepak",
                "senders": ["deepak", "claude", "codex", "neon"],
                "owner_only_rooms": ["agent-bus/emmy-dotmail-test"],
            }
            self.assertEqual(validate_instance_scope(router, cfg), "room_aware")

            # Seed room policies
            router.room("agent-bus", "emmy-dotmail-test", {"autonomy": "auto", "membership": "custom", "participants": ["dot", "claude"]})
            router.room("thermal-intertwiners", "research-1", {"autonomy": "auto", "membership": "inherit"})
            router.room("thermal-intertwiners", "manual-room", {"autonomy": "manual", "membership": "inherit"})
            router.room("thermal-intertwiners", "claude-only", {"autonomy": "auto", "membership": "custom", "participants": ["claude"]})
            router.room("removed-proj", "r1", {"autonomy": "auto", "membership": "inherit"})

            def post_msg(project, room, sender, to="dot"):
                with bus.scoped_context(bus_dir=base / project, agent=sender):
                    return bus.tool_post_message({"thread_id": room, "to": to, "kind": "question", "subject": "hi", "body": "ping"})["id"]

            # Owner in test room -> eligible; peer in test room -> blocked by owner_only_rooms
            post_msg("agent-bus", "emmy-dotmail-test", "deepak")
            post_msg("agent-bus", "emmy-dotmail-test", "claude")
            # Peer in research room -> eligible; manual & excluded rooms -> blocked
            post_msg("thermal-intertwiners", "research-1", "claude")
            post_msg("thermal-intertwiners", "manual-room", "deepak")
            post_msg("thermal-intertwiners", "claude-only", "deepak", to="all")
            # Tombstoned project -> blocked
            post_msg("removed-proj", "r1", "deepak")
            router.unregister_project("removed-proj")

            ids = pending_multi(router, "dot@cloud:email-v1", "dot", cfg)
            self.assertEqual(len(ids), 2)

            # All rooms coalesce into ONE global 31-minute cooldown with content-free wake mail
            state = base / "wake-state.json"
            sent = []
            self.assertTrue(maybe_send(state, ids, "bus@example.com", "dot@example.org", sent.append, now=1000))
            self.assertFalse(maybe_send(state, ids, "bus@example.com", "dot@example.org", sent.append, now=1000 + MIN_INTERVAL - 1))
            self.assertEqual(len(sent), 1)
            msg = BytesParser(policy=policy.default).parsebytes(sent[0])
            self.assertNotIn("thermal-intertwiners", msg.get_content())
            self.assertNotIn("research-1", msg.get_content())

    def test_dotmail_client_room_aware_claim_reply_and_origin_guards(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        srv_url = f"http://127.0.0.1:{port}"
        srv = subprocess.Popen(
            [sys.executable, bus.__file__, "--serve", "--port", str(port), "--token", "admintok"],
            env=dict(os.environ, AGENT_BUS_BASE_DIR=str(base), AGENT_BUS_URL=""),
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(srv.wait, 5)
        self.addCleanup(srv.terminate)

        def req(path, body=None, key="admintok", method=None):
            r = urllib.request.Request(
                f"{srv_url}/api/{path}",
                data=(json.dumps(body).encode() if body is not None else None),
                method=method,
                headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(r, timeout=5) as resp:
                return json.load(resp)

        for _ in range(60):
            try:
                req("projects")
                break
            except urllib.error.URLError:
                time.sleep(0.05)

        # Enroll Mac host + thermal project with dot granted read_write (cloud host must still be clamped to chat_only)
        h_key = req("hosts/register", {"host_id": "mac1", "label": "Mac", "max_mode": "read_write"})["credential"]
        req(
            "hosts/mac1/catalog",
            {"max_mode": "read_write", "projects": [{"slug": "thermal", "name": "Thermal", "available": True, "max_mode": "read_write"}]},
            h_key,
        )
        req(
            "projects/register",
            {"kind": "workspace", "slug": "thermal", "host": "mac1", "default_team": ["claude", "dot"], "workspace_auth": {"dot": "read_write"}},
        )
        dot_agent_tok = req("agent-tokens", {"agent": "dot", "name": "Emmy"})["agentToken"]
        dot_inst_tok = req(
            "instances/register",
            {
                "instance_id": "dot@cloud:email-v1",
                "agent": "dot",
                "host": "cloud",
                "location": "cloud",
                "projects": ["*"],
                "project_defaults": {"*": "dot-cloud"},
                "conversations": [
                    {"project": "agent-bus", "thread_id": "emmy-dotmail-test", "host_conv_id": "dot-test"}
                ],
                "capabilities": {"wake_mode": "email"},
                "autonomy": "auto",
            },
        )["credential"]
        req("instances/dot@cloud:email-v1/heartbeat", {"state": "idle"}, dot_inst_tok)

        cfg = {
            "server_url": srv_url,
            "mode": "room_aware",
            "agent": "dot",
            "instance_id": "dot@cloud:email-v1",
            "agent_token": dot_agent_tok,
            "instance_token": dot_inst_tok,
            "owner": "deepak",
            "senders": ["deepak", "claude", "codex", "neon"],
            "owner_only_rooms": ["agent-bus/emmy-dotmail-test"],
        }
        state = base / "pending.json"

        # Verify cloud client refuses non-chat_only workspace_access
        with self.assertRaisesRegex(ValueError, "cannot accept local workspace access"):
            dot_client.validate_delivery_scope(
                cfg, {"project": "thermal", "thread_id": "r1", "to": "dot", "workspace_access": "read_write"}
            )

        # Peer message in owner-only test room is rejected and failed cleanly
        req("projects/agent-bus/threads/emmy-dotmail-test/policy", {"autonomy": "auto", "membership": "custom", "participants": ["dot", "claude"]}, method="PATCH")
        req("projects/agent-bus/messages", {"thread_id": "emmy-dotmail-test", "agent": "claude", "to": "dot", "subject": "hi", "body": "peer in test room"})
        self.assertIsNone(dot_client.get_request(cfg, state))
        self.assertFalse(state.exists())

        # Peer message in research room is claimed with from_owner=False, owner_authorized_action=False, workspace_access=chat_only
        t = req("projects/thermal/threads", {"title": "Research"})
        tid = t["thread_id"]
        req("projects/thermal/messages", {"thread_id": tid, "agent": "claude", "to": "dot", "kind": "question", "subject": "Check", "body": "Audit Schur-Weyl?"})
        claimed = dot_client.get_request(cfg, state)
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["project"], "thermal")
        self.assertEqual(claimed["thread_id"], tid)
        self.assertEqual(claimed["from"], "claude")
        self.assertFalse(claimed["from_owner"])
        self.assertFalse(claimed["owner_authorized_action"])
        self.assertEqual(claimed["workspace_access"], "chat_only")

        replied = dot_client.reply(cfg, state, "Verified: nonproportional traceless logarithms.")
        self.assertEqual(replied["project"], "thermal")
        self.assertEqual(replied["thread_id"], tid)
        self.assertFalse(state.exists())

        board = req("projects/thermal/board")
        self.assertEqual(board["messages"][0]["from"], "dot")
        self.assertEqual(board["messages"][0]["to"], "claude")
        self.assertEqual(board["messages"][1]["deliveries"][0]["state"], "replied")

        # Astra Finding 2: An ineligible message queued ahead of an eligible message must NOT
        # consume the wake opportunity — a single get_request() skips the ineligible delivery
        # and immediately claims the eligible research delivery.
        req("projects/agent-bus/messages", {"thread_id": "emmy-dotmail-test", "agent": "claude", "to": "dot", "subject": "skip", "body": "disallowed peer"})
        req("projects/thermal/messages", {"thread_id": tid, "agent": "claude", "to": "dot", "kind": "question", "subject": "Follow-up", "body": "Ready for wake?"})
        claimed2 = dot_client.get_request(cfg, state)
        self.assertIsNotNone(claimed2)
        self.assertEqual(claimed2["project"], "thermal")
        self.assertEqual(claimed2["subject"], "Follow-up")

        # Astra Finding 1: Removing dot from the room after claim must immediately revoke the
        # active delivery, reject the reply with 403 (publishing nothing), reject late ack with 409,
        # and clear pending.json.
        saved_lease = json.loads(state.read_text())
        req(f"projects/thermal/threads/{tid}/policy", {"membership": "custom", "participants": ["claude"]}, method="PATCH")
        with self.assertRaises(PermissionError):
            dot_client.reply(cfg, state, "Late unauthorized reply")
        self.assertFalse(state.exists())

        # Verify /tool/post_message is also rejected with 403 for removed agent
        with self.assertRaises(urllib.error.HTTPError) as err_tool:
            req(
                "projects/thermal/tool/post_message",
                {"agent": "dot", "args": {"thread_id": tid, "to": "claude", "kind": "result", "subject": "Late", "body": "Blocked"}},
                dot_agent_tok,
            )
        self.assertEqual(err_tool.exception.code, 403)

        # Verify late ack fails with 409 (Delivery revoked) and no unauthorized message was published
        with self.assertRaises(urllib.error.HTTPError) as err_ack:
            dot_client.ack(cfg, saved_lease, "failed", error="late")
        self.assertEqual(err_ack.exception.code, 409)
        board_after = req("projects/thermal/board")
        self.assertFalse(any("Late unauthorized reply" in m["body"] for m in board_after["messages"]))
        followup_msg = next(m for m in board_after["messages"] if m["subject"] == "Follow-up")
        self.assertEqual(followup_msg["deliveries"][0]["state"], "failed")
        self.assertIn("Removed from room", followup_msg["deliveries"][0]["error"])

        # Also verify removing dot from project default_team revokes active inherit-room delivery
        t_inh = req("projects/thermal/threads", {"title": "Inherit Room", "membership": "inherit"})
        tid_inh = t_inh["thread_id"]
        req("projects/thermal/messages", {"thread_id": tid_inh, "agent": "claude", "to": "dot", "kind": "question", "subject": "Inh", "body": "Team check"})
        claimed3 = dot_client.get_request(cfg, state)
        self.assertIsNotNone(claimed3)
        req("projects/thermal", {"default_team": ["claude"]}, method="PATCH")
        with self.assertRaises(PermissionError):
            dot_client.reply(cfg, state, "Should be blocked after team removal")
        self.assertFalse(state.exists())
        board_inh = req("projects/thermal/board")
        self.assertFalse(any("Should be blocked after team removal" in m["body"] for m in board_inh["messages"]))
