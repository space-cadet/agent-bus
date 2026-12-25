"""On-demand email wake hints for opted-in Agent Bus room(s).

The VPS worker never claims a delivery or sends its content by email. The
recipient claims through the ordinary authenticated SSE stream after waking.
Supports both legacy single-room test mode (default) and T5c room-aware mode
driven by owner-approved room policies while preserving one global 31-minute
cooldown across all rooms.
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
DEFAULT_OWNER = "deepak"
DEFAULT_OWNER_ONLY_ROOMS = frozenset({"agent-bus/emmy-dotmail-test"})


def save(path, state):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        json.dump(state, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def _allowed_senders_for_room(project, room, default_senders, room_senders=None, owner_only_rooms=None, owner=DEFAULT_OWNER):
    room_key = f"{project}/{room}"
    if owner_only_rooms and room_key in owner_only_rooms:
        return {owner}
    if room_senders and room_key in room_senders:
        return set(room_senders[room_key])
    return set(default_senders)


def pending(router, project, room, agent, senders):
    router.sync(project)
    with router.db(write=False) as db:
        policy = router.policy(db, project, room)
        if policy["autonomy"] != "auto":
            return []
        members = router._effective_members(db, project, policy, {agent})
        if agent not in members:
            return []
        rows = db.execute(
            """SELECT id, sender, hops FROM deliveries
               WHERE project=? AND room=? AND agent=?
                 AND state='queued_offline' AND revoked=0
               ORDER BY id""",
            (project, room, agent),
        )
        return [r["id"] for r in rows if r["sender"] in senders
                and r["hops"] <= policy["max_a2a_hops"]]


def pending_multi(router, iid, agent, config):
    """Collect all wake-eligible queued deliveries across owner-approved rooms.

    Enforces:
    - Non-removed projects allowed by instance enrollment + optional config allowlist.
    - Explicit room policy required for wildcard projects.
    - Room policy autonomy == 'auto' and agent in Router._effective_members().
    - Bound room target or instance project_defaults target exists.
    - Per-room sender allowlist with owner-only protection for test rooms.
    - Hop limit <= policy['max_a2a_hops'].
    """
    info = next((x for x in router.instances() if x["instance_id"] == iid), None)
    if not info or info["agent"] != agent:
        return []
    inst_projects = list(info.get("projects") or [])
    wildcard = "*" in inst_projects
    candidates = router.all_projects() if wildcard else inst_projects
    allowed_projects = config.get("allowed_projects")
    if isinstance(allowed_projects, list) and "*" not in allowed_projects:
        allow_set = set(allowed_projects)
        candidates = [p for p in candidates if p in allow_set]
    allowed_rooms = config.get("allowed_rooms")
    allowed_room_set = set(allowed_rooms) if isinstance(allowed_rooms, list) else None

    owner = str(config.get("owner") or DEFAULT_OWNER)
    default_senders = set(config.get("senders") or [owner])
    room_senders = config.get("room_senders") if isinstance(config.get("room_senders"), dict) else {}
    owner_only_rooms = set(config.get("owner_only_rooms") or DEFAULT_OWNER_ONLY_ROOMS)

    removed = router.removed_projects()
    candidates = [p for p in candidates if p not in removed]
    for project in candidates:
        router.sync(project)

    eligible_ids = []
    with router.db(write=False) as db:
        rows = db.execute(
            """SELECT id, project, room, sender, hops FROM deliveries
               WHERE agent=? AND state='queued_offline' AND revoked=0
               ORDER BY sender=? DESC, id""",
            (agent, owner),
        ).fetchall()
        project_defaults = info.get("project_defaults") or {}
        for r in rows:
            project, room = r["project"], r["room"]
            if project not in candidates or router._is_project_removed(db, project):
                continue
            if allowed_room_set is not None and f"{project}/{room}" not in allowed_room_set:
                continue
            explicit_proj = project in inst_projects
            if not explicit_proj and not router.has_explicit_policy(db, project, room):
                continue
            policy = router.policy(db, project, room)
            if policy["autonomy"] != "auto":
                continue
            members = router._effective_members(db, project, policy, {agent})
            if agent not in members:
                continue
            if r["hops"] > policy["max_a2a_hops"]:
                continue
            room_allowed = _allowed_senders_for_room(
                project, room, default_senders,
                room_senders=room_senders,
                owner_only_rooms=owner_only_rooms,
                owner=owner,
            )
            if r["sender"] not in room_allowed:
                continue
            binding = db.execute(
                "SELECT target FROM bindings WHERE agent=? AND host=? AND project=? AND room=?",
                (agent, info["host"], project, room),
            ).fetchone()
            target_id = (
                binding[0]
                if binding
                else project_defaults.get(project) or project_defaults.get("*")
            )
            if not target_id:
                continue
            eligible_ids.append(r["id"])
    return eligible_ids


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


def validate_instance_scope(router, config):
    iid = config["instance_id"]
    if not router.authenticate(iid, config["instance_credential"]):
        raise PermissionError("Instance credential rejected")
    agent = config["agent"]
    info = next(x for x in router.instances() if x["instance_id"] == iid)
    if info["agent"] != agent or info["capabilities"]["wake_mode"] != "email":
        raise ValueError("Instance must be an email-wake worker for configured agent")
    mode = str(config.get("mode") or "single_room")
    if mode == "single_room":
        project, room = config["project"], config["room"]
        if info["projects"] != [project] or info.get("project_defaults"):
            raise ValueError("Instance must be an exact-room email worker")
        with router.db(write=False) as db:
            binds = db.execute(
                "SELECT project,room FROM bindings WHERE agent=? AND host=?",
                (agent, info["host"]),
            ).fetchall()
            if [tuple(x) for x in binds] != [(project, room)]:
                raise ValueError("Instance must bind exactly the configured test room")
    elif mode == "room_aware":
        if not info.get("projects"):
            raise ValueError("Room-aware email worker must declare at least one project or '*'")
        with router.db(write=False) as db:
            has_bind = bool(
                db.execute(
                    "SELECT 1 FROM bindings WHERE agent=? AND host=? LIMIT 1",
                    (agent, info["host"]),
                ).fetchone()
            )
        if not has_bind and not info.get("project_defaults"):
            raise ValueError("Room-aware email worker needs a room binding or project_defaults target")
    else:
        raise ValueError(f"Unsupported dotmail mode: {mode}")
    return mode


def run(config, state_file):
    base = Path(config["base"]).expanduser().resolve()
    mode = str(config.get("mode") or "single_room")
    seed_projects = [config["project"]] if mode == "single_room" else []
    router = Router(base, seed_projects, extract_mentions)
    mode = validate_instance_scope(router, config)
    iid = config["instance_id"]
    agent = config["agent"]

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
                if mode == "single_room":
                    ids = pending(router, config["project"], config["room"], agent, set(config["senders"]))
                else:
                    ids = pending_multi(router, iid, agent, config)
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
