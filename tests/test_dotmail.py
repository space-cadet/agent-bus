import sqlite3
import tempfile
import unittest
from email import policy
from email.parser import BytesParser
from pathlib import Path

from agent_bus_dotmail import MIN_INTERVAL, SUBJECT, maybe_send, pending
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
