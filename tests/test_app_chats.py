import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import agent_bus_agy_sync as agy_sync
import agent_bus_app_chats as app_chats


class AgyDesktopSyncTests(unittest.TestCase):
    def test_sync_writes_0600_and_skips_missing_or_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            with patch.dict(os.environ, {}, clear=True):
                self.assertFalse(agy_sync.sync_agy_desktop(base))
                self.assertFalse((base / "agy-desktop.json").exists())

            with patch.dict(os.environ, {"ANTIGRAVITY_LS_ADDRESS": "http://bad host/path", "ANTIGRAVITY_CSRF_TOKEN": "tok"}, clear=True):
                self.assertFalse(agy_sync.sync_agy_desktop(base))

            with patch.dict(os.environ, {"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:54321", "ANTIGRAVITY_CSRF_TOKEN": "csrf-xyz"}, clear=True):
                self.assertTrue(agy_sync.sync_agy_desktop(base))
                p = base / "agy-desktop.json"
                self.assertTrue(p.is_file())
                mode = stat.S_IMODE(p.stat().st_mode)
                self.assertEqual(mode, 0o600)
                data = json.loads(p.read_text(encoding="utf-8"))
                self.assertEqual(data["ls_address"], "127.0.0.1:54321")
                self.assertEqual(data["csrf_token"], "csrf-xyz")


class AppChatsDriverHelperTests(unittest.TestCase):
    def test_parse_agy_conversations_list(self):
        sample = "\n".join([
            "Saved conversations: 2 (total 1.0 MB)",
            "",
            "ID                                    SIZE      MODIFIED          STATUS  TITLE",
            "aa84b00e-4af9-41cf-af8f-f7b063447336  512.0 KB  2026-12-23 17:12  idle    Do not use tools. Reply OK",
            "6d1ae423-8388-4cc2-9166-4540a64eb4a7  8.2 MB    2026-12-23 18:00  running (untitled)",
        ])
        rows = app_chats._parse_agy_conversations_list(sample)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["app"], "agy-cli")
        self.assertEqual(rows[0]["id"], "aa84b00e-4af9-41cf-af8f-f7b063447336")
        self.assertEqual(rows[0]["status"], "idle")
        self.assertEqual(rows[1]["status"], "running")

    def test_extract_codex_turns(self):
        res = {
            "thread": {
                "turns": [
                    {
                        "items": [
                            {"type": "userMessage", "content": [{"type": "text", "text": "check status"}]},
                            {"type": "commandExecution", "command": "ls -la"},
                            {"type": "agentMessage", "text": "All good."},
                        ]
                    }
                ]
            }
        }
        msgs = app_chats._extract_codex_turns(res)
        self.assertEqual([m["role"] for m in msgs], ["user", "tool", "assistant"])
        self.assertEqual(msgs[0]["text"], "check status")
        self.assertEqual(msgs[2]["text"], "All good.")

    def test_resolve_workspace_cwd_and_match_slug(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "repos" / "demo-proj"
            repo.mkdir(parents=True)
            (base / "workspaces.json").write_text(json.dumps({
                "projects": {"demo-proj": {"path": str(repo)}}
            }))
            cwd, reg = app_chats._resolve_workspace_cwd(base, "codex", "demo-proj")
            self.assertTrue(reg)
            self.assertEqual(cwd, str(repo))
            self.assertEqual(app_chats._match_project_slug(base, str(repo / "sub")), "demo-proj")

            scratch, reg2 = app_chats._resolve_workspace_cwd(base, "codex", "unknown")
            self.assertFalse(reg2)
            self.assertTrue(Path(scratch).is_dir())
            self.assertIn("app-chats/codex", scratch)

    def test_agy_desktop_missing_hook_error(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.dict(os.environ, {}, clear=True):
                chats, st = app_chats.list_agy_desktop_chats(Path(td))
                self.assertEqual(chats, [])
                self.assertFalse(st["available"])
                self.assertIn("hook not refreshed", st["error"].lower())

    def test_read_agy_transcript(self):
        with tempfile.TemporaryDirectory() as td:
            brain = Path(td) / "brain"
            cid = "abc-123"
            log_dir = brain / cid / ".system_generated" / "logs"
            log_dir.mkdir(parents=True)
            (log_dir / "transcript.jsonl").write_text("\n".join([
                json.dumps({"type": "USER_INPUT", "content": "<USER_REQUEST>\nCheck status\n</USER_REQUEST>\n<ADDITIONAL_METADATA>ignored</ADDITIONAL_METADATA>"}),
                json.dumps({"type": "SYSTEM_MESSAGE", "content": "internal"}),
                json.dumps({"type": "PLANNER_RESPONSE", "content": "Everything is green."}),
            ]))
            msgs = app_chats._read_agy_transcript(brain, cid)
            self.assertEqual(len(msgs), 2)
            self.assertEqual(msgs[0], {"role": "user", "text": "Check status"})
            self.assertEqual(msgs[1], {"role": "assistant", "text": "Everything is green."})
            # Path traversal rejected
            self.assertEqual(app_chats._read_agy_transcript(brain, "../escape"), [])


if __name__ == "__main__":
    unittest.main()
