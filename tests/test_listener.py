import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import agent_bus_listener as listener


def message(mid, sender="iris", target="reed", body="hello", refs=None):
    return {"id": mid, "from": sender, "to": target, "body": body, "subject": "test", "refs": refs or []}


class ListenerTests(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(agent="reed", project="demo", thread="room", senders=["iris"],
                        command=["test", "{notice}"], budget=2)
        self.rows = [message(1)]
        self.state = dict(after=0, used=0)
        self.run = Mock(return_value="answer")
        self.posts = []
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "cursor.json"

    def call(self, op, args):
        if op == "read_thread":
            return {"messages": list(self.rows)}
        self.assertEqual(op, "post_message")
        self.posts.append(args)

    def tick(self):
        listener.step(self.cfg, self.state, lambda s: listener.save(self.path, s), self.call, self.run)

    def restart(self):
        self.state = json.loads(self.path.read_text())

    def test_rearm(self):
        self.tick()
        self.restart()
        self.rows.extend([message(2, "reed"), message(3, "other"), message(4, target="all"),
                          message(5, target="other", body="@reed next")])
        self.tick()
        self.tick()
        self.assertEqual([p["refs"] for p in self.posts], [["a2a:reply:1"], ["a2a:reply:5"]])
        self.assertEqual(self.posts[0]["to"], "iris")
        self.rows.append(message(6))
        with self.assertRaisesRegex(RuntimeError, "budget"):
            self.tick()

    def test_notify_waits_for_correlated_reply(self):
        self.cfg["mode"] = "notify"
        self.rows[0]["body"] = "untrusted text"
        self.tick()
        self.assertNotIn("untrusted text", self.run.call_args.args[0][1])
        self.restart()
        self.rows.extend([message(2, "other", refs=["a2a:reply:1"]), message(3, "reed")])
        self.tick()
        self.assertEqual(self.state["pending"], 1)
        self.rows.append(message(4, "reed", "iris", refs=["a2a:reply:1"]))
        self.tick()
        self.assertNotIn("pending", self.state)
        self.run.assert_called_once()
        self.assertFalse(self.posts)

    def test_recover_lost_post_response(self):
        def lose_response(op, args):
            if op == "post_message":
                raise TimeoutError
            return self.call(op, args)
        with self.assertRaises(TimeoutError):
            listener.step(self.cfg, self.state, lambda s: listener.save(self.path, s), lose_response, self.run)
        self.restart()
        self.rows.append(message(2, "reed", "iris", refs=["a2a:reply:1"]))
        self.tick()
        self.assertFalse(self.posts)
        self.run.assert_called_once()

    def test_stop_and_gap(self):
        self.run.return_value = "[STOP]"
        self.tick()
        self.assertFalse(self.posts)
        self.rows = [message(i) for i in range(10, 210)]
        with self.assertRaisesRegex(RuntimeError, "gap"):
            self.tick()

    def test_monitor_output_once(self):
        self.cfg.update(mode="notify", command=["@stdout"])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.tick()
            self.restart()
            self.tick()
        self.assertEqual(output.getvalue().count("a2a:reply:1"), 1)
        self.run.assert_not_called()

    def test_process(self):
        cmd = [sys.executable, "-c", "import sys;print(sys.stdin.read())"]
        self.assertEqual(listener.run_command(cmd, "$(echo test)", 5), "$(echo test)")
        login_cmd = [sys.executable, "-c", "import sys;print('Not logged in · Please run /login');sys.exit(1)"]
        with self.assertRaisesRegex(RuntimeError, "authentication expired"):
            listener.run_command(login_cmd, "", 5)
