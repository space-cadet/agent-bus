import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import agent_bus_bridge as bridge
import agent_bus_listener as listener


def make_msg(mid, sender="deepak", target="claude", body="hi", kind="question", subject="test", refs=None):
    return {
        "id": mid,
        "from": sender,
        "to": target,
        "kind": kind,
        "subject": subject,
        "body": body,
        "refs": refs or [],
    }


class FakeBus:
    REMOTE_URL = "http://127.0.0.1:9999"

    def __init__(self, base_dir, rows):
        self.BASE_BUS_DIR = Path(base_dir)
        self.rows = list(rows)
        self.posts = []

    def get_remote_token(self):
        return "tok"

    def dispatch_tool(self, tool, args):
        if tool == "read_thread":
            return {"messages": list(self.rows)}
        if tool == "post_message":
            self.posts.append(args)
            mid = max((r["id"] for r in self.rows), default=0) + 1
            row = {
                "id": mid,
                "from": args.get("from", "claude"),
                "to": args["to"],
                "kind": args["kind"],
                "subject": args["subject"],
                "body": args["body"],
                "refs": args.get("refs", []),
            }
            self.rows.append(row)
            return {"id": mid}
        raise AssertionError(f"Unexpected tool: {tool}")


class BridgeHelpersTests(unittest.TestCase):
    def test_build_prompt_includes_context_and_respects_bounds(self):
        rows = [
            make_msg(1, "deepak", "all", "first " + "x" * 200),
            make_msg(2, "codex", "deepak", "second reply"),
            make_msg(3, "deepak", "claude", "latest question"),
        ]
        cfg = {
            "senders": ["deepak", "codex", "claude", "all"],
            "history_limit": 2,
            "history_chars": 500,
            "structured_replies": True,
            "max_outgoing_messages": 2,
        }
        prompt = bridge.build_prompt("claude", "claude@mac:room1", "agent-bus", "room-a", rows[-1], rows, cfg)
        self.assertIn("You are claude (instance claude@mac:room1)", prompt)
        self.assertIn("Project: agent-bus | Thread: room-a", prompt)
        self.assertIn("Participants: claude, codex, deepak", prompt)
        self.assertIn("Allowed outgoing targets: codex, deepak", prompt)
        self.assertIn('"second reply"', prompt)
        self.assertEqual(prompt.count('"latest question"'), 1)

    def test_build_prompt_legacy_mode(self):
        msg = make_msg(1, "deepak", "claude", "hello")
        prompt = bridge.build_prompt("claude", "i", "p", "r", msg, [msg], {"include_context": False})
        self.assertTrue(prompt.startswith("Respond briefly in plain text"))
        self.assertNotIn("Recent thread history", prompt)

    def test_parse_reply_variants(self):
        reply, out = bridge.parse_reply("plain answer", "claude", ["codex", "deepak"])
        self.assertEqual((reply, out), ("plain answer", []))

        payload = json.dumps({
            "reply": "Checking with Codex.",
            "messages": [
                {"to": "codex", "kind": "question", "subject": "Check", "body": "What mode?"},
                {"to": "claude", "kind": "question", "body": "self blocked"},
                {"to": "all", "kind": "question", "body": "broadcast blocked"},
                {"to": "evil", "kind": "question", "body": "unknown blocked"},
                {"to": "deepak", "kind": "invalid", "body": "bad kind"},
                {"to": "deepak", "kind": "status", "body": "Update"},
                {"to": "codex", "kind": "note", "body": "over cap"},
            ],
        })
        reply, out = bridge.parse_reply(f"```json\n{payload}\n```", "claude", ["codex", "deepak"], max_messages=2)
        self.assertEqual(reply, "Checking with Codex.")
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["to"], "codex")
        self.assertEqual(out[1]["to"], "deepak")

        broken, out = bridge.parse_reply('{"not_reply": 123}', "claude", ["codex"])
        self.assertEqual((broken, out), ('{"not_reply": 123}', []))

    def test_extract_codex_json(self):
        stream = "\n".join([
            json.dumps({"type": "thread.started", "thread_id": "thr-123"}),
            json.dumps({"type": "turn.started"}),
            json.dumps({"type": "item.completed", "item": {"type": "reasoning", "text": "thinking"}}),
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "first"}}),
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "final"}}),
        ])
        self.assertEqual(bridge.extract_codex_json(stream), ("final", "thr-123"))
        self.assertEqual(bridge.extract_codex_json("plain text"), ("plain text", None))

    def test_workspace_mapping_prompt_and_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            cfg = {
                "project_workspaces": {
                    "thermal-intertwiners": {"path": str(repo), "mode": "read_only"},
                    "shorthand": str(repo),
                }
            }
            self.assertIsNone(bridge.resolve_workspace(cfg, "agent-bus"))
            self.assertEqual(
                bridge.resolve_workspace(cfg, "thermal-intertwiners"),
                {"path": str(repo), "mode": "read_only", "source": "local"},
            )
            self.assertEqual(
                bridge.resolve_workspace(cfg, "shorthand"),
                {"path": str(repo), "mode": "read_only", "source": "local"},
            )
            # Explicit VPS chat_only overrides local mapping
            self.assertIsNone(
                bridge.resolve_workspace(cfg, "thermal-intertwiners", vps_access="chat_only")
            )
            # Shared registry is only granted when VPS authorizes read_only
            shared = {
                "max_mode": "read_only",
                "projects": {
                    "timesarrow": {"path": str(repo), "available": True, "max_mode": "read_only"},
                    "offline-proj": {"path": str(repo), "available": False, "max_mode": "read_only"},
                    "capped-proj": {"path": str(repo), "available": True, "max_mode": "chat_only"},
                },
            }
            self.assertIsNone(
                bridge.resolve_workspace({}, "timesarrow", vps_access=None, shared_registry=shared)
            )
            self.assertEqual(
                bridge.resolve_workspace({}, "timesarrow", vps_access="read_only", shared_registry=shared),
                {"path": str(repo), "mode": "read_only", "source": "shared"},
            )
            self.assertIsNone(
                bridge.resolve_workspace({}, "capped-proj", vps_access="read_only", shared_registry=shared)
            )
            with self.assertRaises(bridge.WorkspaceUnavailableError):
                bridge.resolve_workspace({}, "offline-proj", vps_access="read_only", shared_registry=shared)
            with self.assertRaises(bridge.WorkspaceUnavailableError):
                bridge.resolve_workspace({}, "unknown-proj", vps_access="read_only", shared_registry=shared)
            with self.assertRaises(ValueError):
                bridge.resolve_workspace(
                    {"project_workspaces": {"p": {"path": str(repo), "mode": "write"}}},
                    "p",
                )
            with self.assertRaises(ValueError):
                bridge.resolve_workspace(
                    {"project_workspaces": {"p": str(repo / "missing")}},
                    "p",
                )

            (repo / "README.md").write_text("# Demo\n")
            (repo / ".env").write_text("SECRET=1\n")
            (repo / "memory-bank").mkdir()
            (repo / "memory-bank" / "activeContext.md").write_text("ok\n")
            (repo / "memory-bank-events" / "events").mkdir(parents=True)
            (repo / "memory-bank-events" / "session_cache.md").write_text("ok\n")
            (repo / "memory-bank-events" / "events" / "01.json").write_text("{}\n")

            msg = make_msg(1, "deepak", "claude", "check status")
            ws = bridge.resolve_workspace(cfg, "thermal-intertwiners")
            no_ws_prompt = bridge.build_prompt(
                "claude", "i", "agent-bus", "r", msg, [msg], {"senders": ["deepak"]}
            )
            self.assertIn("Never use tools", no_ws_prompt)
            ws_prompt = bridge.build_prompt(
                "claude",
                "i",
                "thermal-intertwiners",
                "numerics",
                msg,
                [msg],
                {"senders": ["deepak"]},
                workspace=ws,
            )
            self.assertIn(f"Authorized read-only research workspace: {repo}", ws_prompt)
            self.assertIn("Do not modify files", ws_prompt)
            self.assertIn("memory-bank/activeContext.md", ws_prompt)
            self.assertIn("memory-bank-events/session_cache.md", ws_prompt)
            self.assertNotIn(".env", ws_prompt)
            self.assertNotIn("01.json", ws_prompt)
            self.assertNotIn("headless Antigravity sandbox", ws_prompt)

            agy_ws_prompt = bridge.build_prompt(
                "neon",
                "neon@mac:room1",
                "thermal-intertwiners",
                "numerics",
                msg,
                [msg],
                {"senders": ["deepak"], "session_driver": "agy"},
                workspace=ws,
            )
            self.assertIn("headless Antigravity sandbox", agy_ws_prompt)
            self.assertIn("read_file", agy_ws_prompt)
            self.assertIn("NEVER call any MCP tools", agy_ws_prompt)

            claude_cfg = {
                "session_driver": "claude",
                "command": ["claude", "-p", "--restricted", "--tools", "", "--no-session-persistence"],
            }
            plain_cmd, _, _ = bridge.resolve_session_command(claude_cfg, None)
            self.assertIn("", plain_cmd)
            self.assertNotIn("--add-dir", plain_cmd)
            ws_cmd, _, _ = bridge.resolve_session_command(claude_cfg, None, workspace=ws)
            self.assertIn("Read,Glob,Grep", ws_cmd)
            self.assertNotIn("", ws_cmd)
            self.assertEqual(ws_cmd[ws_cmd.index("--add-dir") + 1], str(repo))

            codex_cfg = {
                "session_driver": "codex",
                "command": ["codex", "exec", "--ephemeral", "--sandbox", "read-only", "-"],
            }
            codex_cmd, _, _ = bridge.resolve_session_command(codex_cfg, None, workspace=ws)
            self.assertEqual(codex_cmd[codex_cmd.index("-C") + 1], str(repo))

            agy_cfg = {
                "session_driver": "agy",
                "command": ["agy", "--no-server", "--sandbox", "--mode", "plan"],
            }
            agy_cmd, _, _ = bridge.resolve_session_command(agy_cfg, None, workspace=ws)
            self.assertEqual(agy_cmd[agy_cmd.index("--add-dir") + 1], str(repo))

            # read_write workspace flags for all 3 drivers + host ceiling clamping
            shared_rw = {
                "max_mode": "read_write",
                "projects": {
                    "rw-proj": {"path": str(repo), "available": True, "max_mode": "read_write"},
                    "ro-capped": {"path": str(repo), "available": True, "max_mode": "read_only"},
                },
            }
            ws_rw = bridge.resolve_workspace({}, "rw-proj", vps_access="read_write", shared_registry=shared_rw)
            self.assertEqual(ws_rw, {"path": str(repo), "mode": "read_write", "source": "shared"})
            ws_clamped = bridge.resolve_workspace({}, "ro-capped", vps_access="read_write", shared_registry=shared_rw)
            self.assertEqual(ws_clamped, {"path": str(repo), "mode": "read_only", "source": "shared"})

            claude_rw, _, _ = bridge.resolve_session_command(claude_cfg, None, workspace=ws_rw)
            self.assertIn("Read,Glob,Grep,Edit,Write", claude_rw)
            self.assertIn("acceptEdits", claude_rw)
            codex_rw, _, _ = bridge.resolve_session_command(codex_cfg, None, workspace=ws_rw)
            self.assertIn("workspace-write", codex_rw)
            self.assertNotIn("read-only", codex_rw)
            agy_rw, _, _ = bridge.resolve_session_command(agy_cfg, None, workspace=ws_rw)
            self.assertIn("accept-edits", agy_rw)
            self.assertNotIn("plan", agy_rw)
            rw_prompt = bridge.build_prompt(
                "neon", "neon@mac:room1", "rw-proj", "r", msg, [msg],
                {"senders": ["deepak"], "session_driver": "agy"},
                workspace=ws_rw,
            )
            self.assertIn("Authorized read-write project workspace", rw_prompt)
            self.assertIn("edit_file", rw_prompt)

    def test_resolve_session_command(self):
        claude_cfg = {
            "session_driver": "claude",
            "command": ["claude", "-p", "--no-session-persistence", "--tools", ""],
        }
        argv1, entry1, is_jsonl = bridge.resolve_session_command(claude_cfg, None)
        self.assertFalse(is_jsonl)
        self.assertNotIn("--no-session-persistence", argv1)
        self.assertIn("--session-id", argv1)
        self.assertEqual(entry1["driver"], "claude")
        argv2, entry2, _ = bridge.resolve_session_command(claude_cfg, entry1)
        self.assertIn("--resume", argv2)
        self.assertEqual(argv2[-1], entry1["id"])
        self.assertEqual(entry2, entry1)

        codex_cfg = {
            "session_driver": "codex",
            "command": ["codex", "exec", "--ephemeral", "--sandbox", "read-only", "-"],
        }
        cargv1, centry1, cjson1 = bridge.resolve_session_command(codex_cfg, None)
        self.assertTrue(cjson1)
        self.assertIsNone(centry1)
        self.assertEqual(cargv1, ["codex", "exec", "--sandbox", "read-only", "--json", "-"])
        cargv2, _, cjson2 = bridge.resolve_session_command(codex_cfg, {"driver": "codex", "id": "sid-9"})
        self.assertTrue(cjson2)
        self.assertEqual(cargv2, ["codex", "exec", "--sandbox", "read-only", "resume", "--json", "sid-9", "-"])

        with self.assertRaises(ValueError):
            bridge.resolve_session_command({"session_driver": "unknown", "command": ["x"]}, None)

        agy_cfg = {
            "session_driver": "agy",
            "command": ["agy", "--no-server", "--input-format", "stream-json", "--output-format", "stream-json"],
        }
        aargv1, aentry1, ajson1 = bridge.resolve_session_command(agy_cfg, None)
        self.assertTrue(ajson1)
        self.assertIsNone(aentry1)
        self.assertEqual(aargv1, agy_cfg["command"])
        aargv2, aentry2, ajson2 = bridge.resolve_session_command(agy_cfg, {"driver": "agy", "id": "cid-7"})
        self.assertTrue(ajson2)
        self.assertEqual(aargv2, agy_cfg["command"] + ["--conversation", "cid-7"])
        self.assertEqual(aentry2, {"driver": "agy", "id": "cid-7"})

    def test_extract_agy_json_and_input(self):
        inp = json.loads(bridge.format_agy_input("hello"))
        self.assertEqual(inp, {"event": "user", "message": {"role": "user", "content": "hello"}})
        stream = "\n".join([
            json.dumps({"event": "init", "conversation_id": "cid-1"}),
            json.dumps({
                "event": "result",
                "result": {"conversation_id": "cid-1", "status": "SUCCESS", "response": "answer\n"},
            }),
        ])
        self.assertEqual(bridge.extract_agy_json(stream), ("answer", "cid-1"))
        timeout_stream = json.dumps({
            "event": "result",
            "result": {"conversation_id": "cid-1", "status": "SUCCESS", "response": "", "finished_reason": "print_timeout"},
        })
        with self.assertRaisesRegex(RuntimeError, "print_timeout"):
            bridge.extract_agy_json(timeout_stream)
        denied_stream = "\n".join([
            json.dumps({"event": "init", "conversation_id": "cid-2"}),
            json.dumps({
                "event": "step_update",
                "step_update": {
                    "step_type": "tool",
                    "state": "DENIED",
                    "tool_name": "agy-fast_fast/batch_search",
                },
            }),
            json.dumps({
                "event": "result",
                "result": {"conversation_id": "cid-2", "status": "SUCCESS", "response": ""},
            }),
        ])
        with self.assertRaisesRegex(RuntimeError, "Headless tool permission denied.*batch_search"):
            bridge.extract_agy_json(denied_stream)
        empty_stream = json.dumps({
            "event": "result",
            "result": {"conversation_id": "cid-3", "status": "SUCCESS", "response": ""},
        })
        with self.assertRaisesRegex(RuntimeError, "Empty agy reply"):
            bridge.extract_agy_json(empty_stream)
        self.assertEqual(bridge.extract_agy_json("plain"), ("plain", None))

    def test_sanitize_adapter_error(self):
        self.assertEqual(
            bridge.sanitize_adapter_error(bridge.WorkspaceUnavailableError("missing /Volumes/Data/secret")),
            "Workspace unavailable (directory not found or unmounted)",
        )
        self.assertEqual(
            bridge.sanitize_adapter_error(bridge.subprocess.TimeoutExpired(["agy"], 90)),
            "Adapter timed out",
        )
        self.assertEqual(
            bridge.sanitize_adapter_error(RuntimeError("Headless tool permission denied (agy-fast_fast/batch_search)")),
            "Headless tool permission denied",
        )
        self.assertEqual(
            bridge.sanitize_adapter_error(RuntimeError("agy failed: secret token xyz /Users/deepak/secret.txt")),
            "Headless Antigravity adapter failed",
        )
        self.assertEqual(
            bridge.sanitize_adapter_error(RuntimeError("adapter exited 1")),
            "Adapter exited with status 1",
        )
        self.assertEqual(
            bridge.sanitize_adapter_error(RuntimeError("adapter exited 1 (authentication expired)")),
            "Adapter authentication expired",
        )
        self.assertEqual(
            bridge.sanitize_adapter_error(RuntimeError("internal traceback detail")),
            "Local adapter failed",
        )


class BridgeHandleTests(unittest.TestCase):
    def _make_bridge(self, tmp, cfg, rows):
        bus = FakeBus(tmp, rows)
        b = bridge.Bridge(bus, cfg)
        b.state = {"credential": "cred", "agent": cfg["registration"]["agent"]}
        acks = []
        b.request = lambda path, body=None, stream=False, admin=False: acks.append((path, body)) or {}
        return b, bus, acks

    def _event(self, did, mid, sender="deepak", agent="claude", target="claude-ephemeral", room="r1"):
        return {
            "delivery_id": did,
            "message_id": mid,
            "project": "agent-bus",
            "thread_id": room,
            "from": sender,
            "to": agent,
            "target_conv_id": target,
            "lease_id": f"lease-{did}",
            "lease_expires_at": time.time() + 60,
        }

    def test_persistent_claude_session_and_structured_outgoing(self):
        cfg = {
            "mode": "reply",
            "session_driver": "claude",
            "structured_replies": True,
            "senders": ["deepak", "codex", "claude"],
            "command": ["claude", "-p", "--no-session-persistence", "--tools", ""],
            "registration": {
                "agent": "claude",
                "instance_id": "claude@mac:room1",
                "conversations": [],
                "project_defaults": {"agent-bus": "claude-ephemeral"},
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            rows = [make_msg(1, "deepak", "claude", "Ask Codex about persistence")]
            b, bus, acks = self._make_bridge(tmp, cfg, rows)
            calls = []

            def fake_run(argv, prompt, timeout, cwd=None):
                calls.append((argv, prompt, timeout, cwd))
                if len(calls) == 1:
                    return json.dumps({
                        "reply": "Asking Codex now.",
                        "messages": [{"to": "codex", "kind": "question", "body": "Persistent?"}],
                    })
                return "Yes, we remember turn 1."

            with patch.object(bridge, "run_command", side_effect=fake_run):
                self.assertTrue(b.handle(self._event("d1", 1)))
                self.assertEqual(len(bus.posts), 2)
                self.assertEqual(bus.posts[0]["kind"], "result")
                self.assertEqual(bus.posts[0]["refs"], ["a2a:reply:1"])
                self.assertEqual(bus.posts[1]["to"], "codex")
                self.assertEqual(bus.posts[1]["kind"], "question")
                self.assertEqual(bus.posts[1]["refs"], ["a2a:from:1"])
                self.assertNotIn("agent-bus/r1", b.state.get("pending_deliveries", {}))

                sid = b.state["sessions"]["agent-bus/r1"]["id"]
                self.assertIn("--session-id", calls[0][0])
                self.assertIn(sid, calls[0][0])

                bus.rows.append(make_msg(10, "deepak", "claude", "Remember turn 1?"))
                self.assertTrue(b.handle(self._event("d2", 10)))
                self.assertIn("--resume", calls[1][0])
                self.assertEqual(calls[1][0][-1], sid)
                self.assertEqual(calls[0][3], calls[1][3])
                self.assertIn("Asking Codex now.", calls[1][1])
                self.assertTrue(any(a[1]["state"] == "replied" for a in acks))

    def test_persistent_codex_captures_and_resumes_thread_id(self):
        cfg = {
            "mode": "reply",
            "session_driver": "codex",
            "senders": ["deepak", "codex"],
            "command": ["codex", "exec", "--ephemeral", "--sandbox", "read-only", "-"],
            "registration": {
                "agent": "codex",
                "instance_id": "codex@mac:room1",
                "conversations": [],
                "project_defaults": {"agent-bus": "codex-ephemeral"},
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            b, bus, _ = self._make_bridge(tmp, cfg, [make_msg(1, "deepak", "codex", "first")])
            calls = []

            def fake_run(argv, prompt, timeout, cwd=None):
                calls.append((argv, cwd))
                return "\n".join([
                    json.dumps({"type": "thread.started", "thread_id": "codex-thr-42"}),
                    json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}),
                ])

            with patch.object(bridge, "run_command", side_effect=fake_run):
                self.assertTrue(b.handle(self._event("d1", 1, agent="codex", target="codex-ephemeral")))
                self.assertEqual(
                    b.state["sessions"]["agent-bus/r1"],
                    {"driver": "codex", "id": "codex-thr-42", "workspace_path": "", "workspace_mode": "chat_only"},
                )
                bus.rows.append(make_msg(3, "deepak", "codex", "second"))
                self.assertTrue(b.handle(self._event("d2", 3, agent="codex", target="codex-ephemeral")))
                self.assertIn("resume", calls[1][0])
                self.assertIn("codex-thr-42", calls[1][0])
                self.assertEqual(calls[0][1], calls[1][1])

    def test_persistent_agy_captures_and_resumes_conversation_id(self):
        cfg = {
            "mode": "reply",
            "session_driver": "agy",
            "senders": ["deepak", "neon"],
            "command": ["agy", "--no-server", "--sandbox", "--mode", "plan", "--input-format", "stream-json", "--output-format", "stream-json"],
            "registration": {
                "agent": "neon",
                "instance_id": "neon@mac:room1",
                "conversations": [],
                "project_defaults": {"agent-bus": "neon-persistent"},
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            b, bus, _ = self._make_bridge(tmp, cfg, [make_msg(1, "deepak", "neon", "first")])
            calls = []

            def fake_run(argv, prompt, timeout, cwd=None):
                calls.append((argv, prompt, cwd))
                payload = json.loads(prompt)
                self.assertEqual(payload["event"], "user")
                return "\n".join([
                    json.dumps({"event": "init", "conversation_id": "agy-conv-77"}),
                    json.dumps({"event": "result", "result": {"conversation_id": "agy-conv-77", "status": "SUCCESS", "response": "ok"}}),
                ])

            with patch.object(bridge, "run_command", side_effect=fake_run):
                self.assertTrue(b.handle(self._event("d1", 1, agent="neon", target="neon-persistent")))
                self.assertEqual(
                    b.state["sessions"]["agent-bus/r1"],
                    {"driver": "agy", "id": "agy-conv-77", "workspace_path": "", "workspace_mode": "chat_only"},
                )
                bus.rows.append(make_msg(3, "deepak", "neon", "second"))
                self.assertTrue(b.handle(self._event("d2", 3, agent="neon", target="neon-persistent")))
                self.assertIn("--conversation", calls[1][0])
                self.assertIn("agy-conv-77", calls[1][0])
                self.assertEqual(calls[0][2], calls[1][2])

    def test_failed_reply_does_not_persist_new_session_id(self):
        agy_cfg = {
            "mode": "reply",
            "session_driver": "agy",
            "senders": ["deepak", "neon"],
            "command": ["agy", "--no-server", "--input-format", "stream-json", "--output-format", "stream-json"],
            "registration": {
                "agent": "neon",
                "instance_id": "neon@mac:room1",
                "conversations": [],
                "project_defaults": {"agent-bus": "neon-persistent"},
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            b, _, acks = self._make_bridge(tmp, agy_cfg, [make_msg(1, "deepak", "neon", "first")])
            empty_stream = "\n".join([
                json.dumps({"event": "init", "conversation_id": "agy-conv-empty"}),
                json.dumps({"event": "result", "result": {"conversation_id": "agy-conv-empty", "status": "SUCCESS", "response": ""}}),
            ])
            with patch.object(bridge, "run_command", return_value=empty_stream):
                with self.assertRaisesRegex(RuntimeError, "Empty agy reply"):
                    b.handle(self._event("d1", 1, agent="neon", target="neon-persistent"))
            self.assertNotIn("agent-bus/r1", b.state.get("sessions", {}))
            self.assertEqual(acks[-1][1]["error"], "Adapter returned an empty reply")

            oversized_stream = "\n".join([
                json.dumps({"event": "init", "conversation_id": "agy-conv-big"}),
                json.dumps({"event": "result", "result": {"conversation_id": "agy-conv-big", "status": "SUCCESS", "response": "x" * (bridge.MAX_REPLY_CHARS + 1)}}),
            ])
            with patch.object(bridge, "run_command", return_value=oversized_stream):
                with self.assertRaisesRegex(RuntimeError, "Invalid reply"):
                    b.handle(self._event("d2", 1, agent="neon", target="neon-persistent"))
            self.assertNotIn("agent-bus/r1", b.state.get("sessions", {}))

        codex_cfg = {
            "mode": "reply",
            "session_driver": "codex",
            "senders": ["deepak", "codex"],
            "command": ["codex", "exec", "--sandbox", "read-only", "-"],
            "registration": {
                "agent": "codex",
                "instance_id": "codex@mac:room1",
                "conversations": [],
                "project_defaults": {"agent-bus": "codex-ephemeral"},
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            b, _, _ = self._make_bridge(tmp, codex_cfg, [make_msg(1, "deepak", "codex", "first")])
            empty_codex = json.dumps({"type": "thread.started", "thread_id": "codex-thr-empty"})
            with patch.object(bridge, "run_command", return_value=empty_codex):
                with self.assertRaisesRegex(RuntimeError, "Invalid reply"):
                    b.handle(self._event("d1", 1, agent="codex", target="codex-ephemeral"))
            self.assertNotIn("agent-bus/r1", b.state.get("sessions", {}))

    def test_session_auto_invalidates_on_workspace_permission_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "TimesArrow"
            repo.mkdir()
            ws_file = root / "workspaces.json"
            ws_file.write_text(json.dumps({
                "version": 1,
                "host_id": "mac1",
                "max_mode": "read_only",
                "projects": {
                    "timesarrow": {"path": str(repo), "available": True, "max_mode": "read_only"}
                },
            }))
            cfg = {
                "mode": "reply",
                "session_driver": "codex",
                "workspaces_file": str(ws_file),
                "senders": ["deepak", "codex"],
                "command": ["codex", "exec", "--sandbox", "read-only", "-"],
                "registration": {
                    "agent": "codex",
                    "instance_id": "codex@mac:room1",
                    "conversations": [],
                    "project_defaults": {"*": "codex-ephemeral"},
                },
            }
            rows = [make_msg(1, "deepak", "codex", "chat only turn")]
            b, bus, _ = self._make_bridge(tmp, cfg, rows)
            calls = []

            def fake_run(argv, prompt, timeout, cwd=None):
                calls.append((argv, cwd))
                sid = f"codex-thr-{len(calls)}"
                return "\n".join([
                    json.dumps({"type": "thread.started", "thread_id": sid}),
                    json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": f"reply {len(calls)}"}}),
                ])

            def ev(did, mid, ws_access):
                e = self._event(did, mid, agent="codex", target="codex-ephemeral", room="sec10")
                e["project"] = "timesarrow"
                e["workspace_access"] = ws_access
                return e

            with patch.object(bridge, "run_command", side_effect=fake_run):
                # 1. Start in chat_only mode
                self.assertTrue(b.handle(ev("d1", 1, "chat_only")))
                self.assertNotIn("resume", calls[0][0])
                self.assertNotEqual(calls[0][1], repo)
                self.assertEqual(b.state["sessions"]["timesarrow/sec10"]["workspace_mode"], "chat_only")

                # 2. Grant read_only -> session must invalidate and start fresh in repo cwd
                bus.rows.append(make_msg(2, "deepak", "codex", "read repo"))
                self.assertTrue(b.handle(ev("d2", 2, "read_only")))
                self.assertNotIn("resume", calls[1][0])
                self.assertEqual(calls[1][1], repo)
                self.assertEqual(b.state["sessions"]["timesarrow/sec10"]["id"], "codex-thr-2")
                self.assertEqual(b.state["sessions"]["timesarrow/sec10"]["workspace_mode"], "read_only")

                # 3. Same read_only permission -> resumes codex-thr-2
                bus.rows.append(make_msg(3, "deepak", "codex", "follow up"))
                self.assertTrue(b.handle(ev("d3", 3, "read_only")))
                self.assertIn("resume", calls[2][0])
                self.assertIn("codex-thr-2", calls[2][0])

                # 4. Revoke back to chat_only -> session must invalidate and drop repo cwd
                bus.rows.append(make_msg(4, "deepak", "codex", "revoked"))
                self.assertTrue(b.handle(ev("d4", 4, "chat_only")))
                self.assertNotIn("resume", calls[3][0])
                self.assertNotEqual(calls[3][1], repo)
                self.assertEqual(b.state["sessions"]["timesarrow/sec10"]["id"], "codex-thr-4")
                self.assertEqual(b.state["sessions"]["timesarrow/sec10"]["workspace_mode"], "chat_only")

                # 5. Grant read_write -> fresh session with workspace-write, then retract to read_only -> fresh session again
                ws_file.write_text(json.dumps({
                    "version": 1,
                    "host_id": "mac1",
                    "max_mode": "read_write",
                    "projects": {
                        "timesarrow": {"path": str(repo), "available": True, "max_mode": "read_write"}
                    },
                }))
                b._workspace_cache.clear()
                bus.rows.append(make_msg(5, "deepak", "codex", "edit file"))
                self.assertTrue(b.handle(ev("d5", 5, "read_write")))
                self.assertNotIn("resume", calls[4][0])
                self.assertIn("workspace-write", calls[4][0])
                self.assertEqual(b.state["sessions"]["timesarrow/sec10"]["workspace_mode"], "read_write")

                bus.rows.append(make_msg(6, "deepak", "codex", "retract write"))
                self.assertTrue(b.handle(ev("d6", 6, "read_only")))
                self.assertNotIn("resume", calls[5][0])
                self.assertIn("read-only", calls[5][0])
                self.assertEqual(b.state["sessions"]["timesarrow/sec10"]["workspace_mode"], "read_only")

    def test_pending_clears_after_failure_and_blocks_duplicate_crash_guard(self):
        cfg = {
            "mode": "reply",
            "senders": ["deepak", "claude"],
            "command": ["claude"],
            "registration": {
                "agent": "claude",
                "instance_id": "claude@mac:room1",
                "conversations": [],
                "project_defaults": {"agent-bus": "claude-ephemeral"},
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            b, bus, acks = self._make_bridge(tmp, cfg, [make_msg(1, "deepak", "claude", "boom")])
            with patch.object(bridge, "run_command", side_effect=RuntimeError("boom")):
                with self.assertRaises(RuntimeError):
                    b.handle(self._event("d1", 1))
            self.assertNotIn("agent-bus/r1", b.state.get("pending_deliveries", {}))
            self.assertEqual(acks[-1][1]["state"], "failed")
            self.assertEqual(acks[-1][1]["error"], "Local adapter failed")

            # Missing/unmounted workspace surfaces a sanitized explanation without leaking host path
            b.cfg["project_workspaces"] = {"agent-bus": {"path": str(Path(tmp) / "unmounted"), "mode": "read_only"}}
            with self.assertRaises(bridge.WorkspaceUnavailableError):
                b.handle(self._event("d2", 1))
            self.assertEqual(
                acks[-1][1]["error"],
                "Workspace unavailable (directory not found or unmounted)",
            )
            b.cfg.pop("project_workspaces", None)

            b.state["pending_deliveries"]["agent-bus/r1"] = "d1"
            self.assertFalse(b.handle(self._event("d1", 1)))
            self.assertEqual(acks[-1][1]["error"], "Manual review required before repeat activation")

            bus.rows.append(make_msg(2, "claude", "deepak", "done", kind="result", refs=["a2a:reply:1"]))
            self.assertTrue(b.handle(self._event("d1", 1)))
            self.assertNotIn("agent-bus/r1", b.state["pending_deliveries"])

    def test_same_session_calls_are_serialized(self):
        cfg = {
            "mode": "reply",
            "senders": ["deepak", "claude"],
            "command": ["claude"],
            "registration": {
                "agent": "claude",
                "instance_id": "claude@mac:room1",
                "conversations": [],
                "project_defaults": {"agent-bus": "claude-ephemeral"},
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            b, _, _ = self._make_bridge(
                tmp, cfg, [make_msg(1, "deepak", "claude", "a"), make_msg(2, "deepak", "claude", "b")]
            )
            active = 0
            max_active = 0
            guard = threading.Lock()

            def slow_run(argv, prompt, timeout, cwd=None):
                nonlocal active, max_active
                with guard:
                    active += 1
                    max_active = max(max_active, active)
                time.sleep(0.05)
                with guard:
                    active -= 1
                return "ok"

            with patch.object(bridge, "run_command", side_effect=slow_run):
                t1 = threading.Thread(target=b.handle, args=(self._event("d1", 1),))
                t2 = threading.Thread(target=b.handle, args=(self._event("d2", 2),))
                t1.start()
                t2.start()
                t1.join()
                t2.join()
            self.assertEqual(max_active, 1)

    def test_run_command_respects_stable_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            stable = Path(tmp) / "nested" / "session"
            cmd = [sys.executable, "-c", "import os;print(os.getcwd())"]
            out = listener.run_command(cmd, "", 5, cwd=stable)
            self.assertEqual(Path(out).resolve(), stable.resolve())
            self.assertTrue(stable.is_dir())

    def test_registered_project_prefers_shared_registry_over_stale_legacy_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            cfg = {"project_workspaces": {"lab": {"path": str(repo), "mode": "read_only"}}}
            shared = {
                "max_mode": "read_write",
                "projects": {"lab": {"path": str(repo), "available": True, "max_mode": "read_write"}},
            }
            # VPS-registered read_write must not be silently downgraded by a stale legacy local mapping
            ws = bridge.resolve_workspace(cfg, "lab", vps_access="read_write", shared_registry=shared)
            self.assertEqual(ws, {"path": str(repo), "mode": "read_write", "source": "shared"})
            # Unregistered legacy call still uses local mapping
            ws_legacy = bridge.resolve_workspace(cfg, "lab", vps_access=None, shared_registry=shared)
            self.assertEqual(ws_legacy, {"path": str(repo), "mode": "read_only", "source": "local"})

    def test_revoke_and_regrant_between_turns_invalidates_session_via_auth_epoch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "Lab"
            repo.mkdir()
            ws_file = root / "workspaces.json"
            ws_file.write_text(json.dumps({
                "version": 1,
                "host_id": "mac1",
                "max_mode": "read_write",
                "projects": {"lab": {"path": str(repo), "available": True, "max_mode": "read_write"}},
            }))
            cfg = {
                "mode": "reply",
                "session_driver": "codex",
                "workspaces_file": str(ws_file),
                "senders": ["deepak", "codex"],
                "command": ["codex", "exec", "--sandbox", "read-only", "-"],
                "registration": {
                    "agent": "codex",
                    "instance_id": "codex@mac:room1",
                    "conversations": [],
                    "project_defaults": {"*": "codex-ephemeral"},
                },
            }
            b, bus, _ = self._make_bridge(tmp, cfg, [make_msg(1, "deepak", "codex", "turn 1")])
            calls = []

            def fake_run(argv, prompt, timeout, cwd=None):
                calls.append(argv)
                sid = f"codex-thr-{len(calls)}"
                return "\n".join([
                    json.dumps({"type": "thread.started", "thread_id": sid}),
                    json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": f"ok {len(calls)}"}}),
                ])

            def ev(did, mid, epoch):
                e = self._event(did, mid, agent="codex", target="codex-ephemeral", room="r1")
                e["project"] = "lab"
                e["workspace_access"] = "read_write"
                e["workspace_auth_epoch"] = epoch
                return e

            with patch.object(bridge, "run_command", side_effect=fake_run):
                self.assertTrue(b.handle(ev("d1", 1, epoch=1)))
                self.assertEqual(b.state["sessions"]["lab/r1"]["id"], "codex-thr-1")
                self.assertEqual(b.state["sessions"]["lab/r1"]["workspace_auth_epoch"], 1)

                # Same epoch -> resumes codex-thr-1
                bus.rows.append(make_msg(2, "deepak", "codex", "turn 2"))
                self.assertTrue(b.handle(ev("d2", 2, epoch=1)))
                self.assertIn("resume", calls[1])

                # Revoked (epoch 2) and regranted (epoch 3) between turns -> MUST start fresh session
                bus.rows.append(make_msg(3, "deepak", "codex", "turn 3"))
                self.assertTrue(b.handle(ev("d3", 3, epoch=3)))
                self.assertNotIn("resume", calls[2])
                self.assertEqual(b.state["sessions"]["lab/r1"]["id"], "codex-thr-3")
                self.assertEqual(b.state["sessions"]["lab/r1"]["workspace_auth_epoch"], 3)

    def test_active_subprocess_killed_on_revocation_cancellation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "DisposableRepo"
            repo.mkdir()
            marker_file = repo / "should_not_exist.txt"
            ws_file = root / "workspaces.json"
            ws_file.write_text(json.dumps({
                "version": 1,
                "host_id": "mac1",
                "max_mode": "read_write",
                "projects": {"lab": {"path": str(repo), "available": True, "max_mode": "read_write"}},
            }))
            script = (
                "import pathlib, time; "
                "time.sleep(2.5); "
                f"pathlib.Path({str(marker_file)!r}).write_text('written'); "
                "print('done')"
            )
            cfg = {
                "mode": "reply",
                "workspaces_file": str(ws_file),
                "senders": ["deepak", "claude"],
                "command": [sys.executable, "-c", script],
                "timeout": 10,
                "registration": {
                    "agent": "claude",
                    "instance_id": "claude@mac:room1",
                    "conversations": [],
                    "project_defaults": {"*": "claude-ephemeral"},
                },
            }
            b, bus, acks = self._make_bridge(tmp, cfg, [make_msg(1, "deepak", "claude", "write file")])
            b.state["sessions"] = {"lab/r1": {"driver": "claude", "id": "old-sid", "workspace_path": str(repo), "workspace_mode": "read_write", "workspace_auth_epoch": 1}}
            ev = self._event(77, 1, agent="claude", target="claude-ephemeral", room="r1")
            ev["project"] = "lab"
            ev["workspace_access"] = "read_write"
            ev["workspace_auth_epoch"] = 1

            def cancel_soon():
                time.sleep(0.25)
                b._cancel_delivery(77)

            t = threading.Thread(target=cancel_soon, daemon=True)
            t.start()
            t0 = time.monotonic()
            res = b.handle(ev)
            elapsed = time.monotonic() - t0
            self.assertFalse(res)
            self.assertLess(elapsed, 2.0)
            self.assertFalse(marker_file.exists())
            self.assertEqual(bus.posts, [])
            self.assertNotIn("lab/r1", b.state.get("sessions", {}))
            self.assertTrue(any(a[1].get("error") == "Workspace access revoked" for a in acks))

    def test_disposable_repo_concurrent_writers_serialized_by_os_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "DisposableRepo"
            repo.mkdir()
            counter_file = repo / "counter.txt"
            counter_file.write_text("0")
            ws_file = root / "workspaces.json"
            ws_file.write_text(json.dumps({
                "version": 1,
                "host_id": "mac1",
                "max_mode": "read_write",
                "projects": {"lab": {"path": str(repo), "available": True, "max_mode": "read_write"}},
            }))
            # Non-atomic read -> sleep -> write that would lose an update if two writers overlap
            writer_script = (
                "import pathlib, time; "
                f"p = pathlib.Path({str(counter_file)!r}); "
                "n = int(p.read_text().strip()); "
                "time.sleep(0.15); "
                "p.write_text(str(n + 1)); "
                "print(f'incremented to {n + 1}')"
            )

            def make_worker(agent_name):
                cfg = {
                    "mode": "reply",
                    "workspaces_file": str(ws_file),
                    "senders": ["deepak", agent_name],
                    "command": [sys.executable, "-c", writer_script],
                    "timeout": 10,
                    "registration": {
                        "agent": agent_name,
                        "instance_id": f"{agent_name}@mac:room1",
                        "conversations": [],
                        "project_defaults": {"*": f"{agent_name}-ephemeral"},
                    },
                }
                return self._make_bridge(tmp, cfg, [make_msg(1, "deepak", agent_name, "increment")])

            b1, bus1, _ = make_worker("claude")
            b2, bus2, _ = make_worker("codex")
            ev1 = self._event(101, 1, agent="claude", target="claude-ephemeral", room="r1")
            ev1.update(project="lab", workspace_access="read_write", workspace_auth_epoch=1)
            ev2 = self._event(102, 1, agent="codex", target="codex-ephemeral", room="r2")
            ev2.update(project="lab", workspace_access="read_write", workspace_auth_epoch=1)

            results = []
            t1 = threading.Thread(target=lambda: results.append(b1.handle(ev1)))
            t2 = threading.Thread(target=lambda: results.append(b2.handle(ev2)))
            t1.start()
            t2.start()
            t1.join(timeout=10)
            t2.join(timeout=10)

            self.assertEqual(results, [True, True])
            self.assertEqual(counter_file.read_text().strip(), "2")
            self.assertEqual(len(bus1.posts), 1)
            self.assertEqual(len(bus2.posts), 1)

    def test_extract_stream_meta_and_collectors(self):
        # Codex stream metadata
        codex_stream = "\n".join([
            json.dumps({"type": "thread.started", "thread_id": "thr-99"}),
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "hello codex"}}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 120, "output_tokens": 30, "cached_input_tokens": 50}}),
        ])
        text, tid, meta = bridge.extract_codex_json_with_meta(codex_stream)
        self.assertEqual((text, tid), ("hello codex", "thr-99"))
        self.assertEqual(meta["usage"]["total_tokens"], 150)
        self.assertEqual(meta["usage"]["cache_read_tokens"], 50)

        # Claude stream-json metadata
        claude_stream = "\n".join([
            json.dumps({"type": "system", "subtype": "init", "model": "claude-opus-5-6"}),
            json.dumps({"type": "rate_limit_event", "rate_limit_info": {"five_hour": {"used_percentage": 42.5, "resets_at": 1800000000}}}),
            json.dumps({
                "type": "result",
                "result": "hello claude",
                "duration_ms": 2500,
                "total_cost_usd": 0.015,
                "usage": {"input_tokens": 200, "output_tokens": 40, "output_tokens_details": {"thinking_tokens": 12}},
                "is_error": False,
            }),
        ])
        ctext, cmeta = bridge.extract_claude_json_with_meta(claude_stream)
        self.assertEqual(ctext, "hello claude")
        self.assertEqual(cmeta["model"], "claude-opus-5-6")
        self.assertEqual(cmeta["duration_sec"], 2.5)
        self.assertEqual(cmeta["usage"]["total_tokens"], 240)
        self.assertEqual(cmeta["usage"]["thinking_tokens"], 12)
        self.assertEqual(cmeta["usage"]["cost_usd"], 0.015)
        parsed_q = bridge._parse_rate_limits_dict(cmeta["rate_limits"])
        self.assertEqual(parsed_q[0]["used_percent"], 42.5)

        # Claude auth expired error mapping
        claude_err = json.dumps({
            "type": "result",
            "result": "billing error",
            "is_error": True,
            "api_error_code": "oauth_not_allowed_for_organization",
        })
        with self.assertRaisesRegex(RuntimeError, "Adapter authentication expired"):
            bridge.extract_claude_json_with_meta(claude_err)

        # Agy stream-json metadata
        agy_stream = json.dumps({
            "event": "result",
            "result": {
                "conversation_id": "conv-1",
                "status": "OK",
                "response": "hello agy",
                "duration_seconds": 1.8,
                "usage": {"input_tokens": 80, "output_tokens": 20, "thinking_tokens": 5, "total_tokens": 105},
            },
        })
        atext, acid, ameta = bridge.extract_agy_json_with_meta(agy_stream)
        self.assertEqual((atext, acid), ("hello agy", "conv-1"))
        self.assertEqual(ameta["duration_sec"], 1.8)
        self.assertEqual(ameta["usage"]["total_tokens"], 105)

        # Claude local cache collector + statusLine dump + stats cache (zero live network calls)
        with tempfile.TemporaryDirectory() as td:
            c_home = Path(td) / "claude-home"
            bus_base = Path(td) / "bus"
            (c_home / "cache" / "model-catalog").mkdir(parents=True)
            (bus_base / "telemetry").mkdir(parents=True)
            (c_home / "cache" / "model-catalog" / "acct-cc.json").write_text(json.dumps({
                "fetchedAt": 1798000000000,
                "catalog": {
                    "config": {"models": [{"id": "claude-opus-5-6"}, {"id": "claude-sonnet-5-6"}]},
                    "state": {"model": "claude-opus-5-6"},
                },
            }))
            (bus_base / "telemetry" / "claude.json").write_text(json.dumps({
                "rate_limits": {
                    "five_hour": {"used_percentage": 23.0, "resets_at": 1800000000},
                    "seven_day": {"used_percentage": 41.0, "resets_at": 1800500000},
                },
            }))
            (c_home / "stats-cache.json").write_text(json.dumps({
                "lastComputedDate": "2026-12-24",
                "totalSessions": 10,
                "totalMessages": 200,
                "modelUsage": {"claude-opus-5-6": {"inputTokens": 500, "outputTokens": 250}},
            }))
            snap = bridge.collect_claude_telemetry("", base_dir=bus_base, claude_home=c_home)
            self.assertEqual(snap["models"], ["claude-opus-5-6", "claude-sonnet-5-6"])
            self.assertEqual(snap["default_model"], "claude-opus-5-6")
            self.assertEqual(snap["quota_source"], "claude_statusline")
            self.assertEqual(len(snap["quotas"]), 2)
            self.assertEqual(snap["usage_summary"]["total_tokens"], 750)

        # Agy models/usage parser helpers
        models = bridge._parse_agy_models_output("Fetching available models...\n- gemini-helium\ngemini-carbon  (default)\n")
        self.assertEqual(models, ["gemini-helium", "gemini-carbon"])
        quotas, plan = bridge._parse_agy_usage_json({
            "plan": "pro",
            "buckets": [{"name": "Daily", "remaining_fraction": 0.25, "resets_at": 1800000000}],
        })
        self.assertEqual(plan, "pro")
        self.assertEqual(quotas[0]["used_percent"], 75.0)

        # Real agy 1.6.4 nested command.data.groups[].buckets[] shape with ISO reset_time
        real_agy_quotas, _ = bridge._parse_agy_usage_json({
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.834, "reset_time": "2027-01-02T17:55:04Z"},
                                {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.912, "reset_time": "2026-12-27T21:40:32Z"},
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 1},
                                {"id": "3p-5h", "window": "5h", "remaining_fraction": 1},
                            ],
                        },
                    ]
                },
            },
        })
        self.assertEqual(len(real_agy_quotas), 4)
        self.assertEqual(real_agy_quotas[0]["label"], "Gemini · 7d")
        self.assertEqual(real_agy_quotas[0]["used_percent"], 16.6)
        self.assertEqual(real_agy_quotas[0]["window_mins"], 10080)
        self.assertGreater(real_agy_quotas[0]["resets_at"], 1798000000)
        self.assertEqual(real_agy_quotas[1]["label"], "Gemini · 5h")
        self.assertEqual(real_agy_quotas[1]["used_percent"], 8.8)
        self.assertEqual(real_agy_quotas[2]["label"], "Claude/GPT · 7d")
        self.assertEqual(real_agy_quotas[2]["used_percent"], 0.0)

        # Live agy CLI sign-in-required error handled gracefully
        with patch("agent_bus_bridge.subprocess.run") as mock_run:
            mock_run.return_value = type("R", (), {"returncode": 1, "stdout": "", "stderr": "Error: Please sign in to view available models."})()
            asnap = bridge.collect_agy_telemetry("/usr/local/bin/agy")
            self.assertIn("not signed in", asnap["probe_error"])
            self.assertEqual(mock_run.call_count, 1)
