"""On-demand email wake hints for one explicitly opted-in Agent Bus room.

The VPS worker never claims a delivery or sends its content by email. The
recipient claims through the ordinary authenticated SSE stream after waking.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import signal
import subprocess
import tempfile
import time
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate
from pathlib import Path

from agent_bus_mcp import extract_mentions
from agent_bus_router import Router

MIN_INTERVAL = 31 * 60
SUBJECT = "AGENT-BUS-EMMY-WAKE-V1"
EMAIL_RE = re.compile(r"[a-zA-Z0-9_.+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}\Z")


def save(path, state):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        json.dump(state, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def pending(router, project, room, agent, senders):
    router.sync(project)
    with router.db() as db:
        policy = router.policy(db, project, room)
        if policy["autonomy"] != "auto" or agent not in policy["participants"]:
            return []
        rows = db.execute(
            """SELECT id, sender, hops FROM deliveries WHERE project=? AND room=?
               AND agent=? AND state='queued_offline' ORDER BY id""",
            (project, room, agent),
        )
        return [r["id"] for r in rows if r["sender"] in senders
                and r["hops"] <= policy["max_a2a_hops"]]


def wake_mail(sender, recipient, now):
    if not EMAIL_RE.fullmatch(sender) or not EMAIL_RE.fullmatch(recipient):
        raise ValueError("Invalid configured mail address")
    msg = EmailMessage(policy=SMTP)
    msg["From"], msg["To"], msg["Subject"] = sender, recipient, SUBJECT
    msg["Date"] = formatdate(now, usegmt=True)
    msg.set_content("Agent Bus wake hint. Retrieve authorised work from the authenticated bus.\n")
    return msg.as_bytes()


def maybe_send(state_file, ids, sender, recipient, send, now=None):
    """Coalesce into one mail. Reserve the interval before SMTP submission."""
    now = time.time() if now is None else now
    if not ids:
        return False
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    last = state.get("last_attempt")
    if last is not None and now - last < MIN_INTERVAL:
        return False
    # A failed or ambiguous submission consumes the cooldown too: no mail storms.
    save(state_file, {"last_attempt": now, "pending_count": len(ids)})
    send(wake_mail(sender, recipient, now))
    return True


def run(config, state_file):
    base = Path(config["base"]).expanduser().resolve()
    router = Router(base, [config["project"]], extract_mentions)
    iid = config["instance_id"]
    if not router.authenticate(iid, config["instance_credential"]):
        raise PermissionError("Instance credential rejected")
    agent, project, room = config["agent"], config["project"], config["room"]
    info = next(x for x in router.instances() if x["instance_id"] == iid)
    if (info["agent"] != agent or info["projects"] != [project]
            or info["capabilities"]["wake_mode"] != "email"
            or info.get("project_defaults")):
        raise ValueError("Instance must be an exact-room email worker")
    with router.db() as db:
        binds = db.execute("SELECT project,room FROM bindings WHERE agent=? AND host=?",
                           (agent, info["host"])).fetchall()
        if [tuple(x) for x in binds] != [(project, room)]:
            raise ValueError("Instance must bind exactly the configured test room")
    def submit(data):
        subprocess.run(["/usr/sbin/sendmail", "-i", "-f", config["sender"], config["recipient"]],
                       input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       check=True, timeout=30)
    def stop(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    state_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with state_file.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            while True:
                # Router owns leases. The notifier only keeps the instance available.
                router.register({"state": "idle"}, iid)
                ids = pending(router, project, room, agent, set(config["senders"]))
                try:
                    if maybe_send(state_file, ids, config["sender"], config["recipient"], submit):
                        print(f"Sent one wake hint for {len(ids)} pending delivery(s)", flush=True)
                except (OSError, subprocess.SubprocessError):
                    print("Wake mail submission failed; cooldown retained", flush=True)
                time.sleep(15)
        except KeyboardInterrupt:
            pass
        finally:
            router.register({"state": "offline"}, iid)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--state", required=True, type=Path)
    args = parser.parse_args()
    run(json.loads(args.config.read_text()), args.state)


if __name__ == "__main__":
    main()
