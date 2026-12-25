"""Claim and answer on-demand deliveries for an authenticated Dot cloud worker.

The credentials file contains separate scoped agent and instance tokens.
Email is a wake hint only; no mail data enters these requests.
Defaults to strict single-room test mode (agent-bus/emmy-dotmail-test, owner only)
unless the credentials file explicitly opts into T5c room_aware mode.
"""
import argparse
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://quantumofgravity.com/agent-bus-api"
PROJECT, ROOM, AGENT = "agent-bus", "emmy-dotmail-test", "dot"
INSTANCE = "dot@cloud:email-v1"
OWNER = "deepak"
SENDERS = {OWNER}
DEFAULT_OWNER_ONLY_ROOMS = frozenset({f"{PROJECT}/{ROOM}"})


def _cfg_base(cfg):
    return str(cfg.get("server_url") or BASE).rstrip("/")


def _cfg_agent(cfg):
    return str(cfg.get("agent") or AGENT)


def _cfg_instance(cfg):
    return str(cfg.get("instance_id") or INSTANCE)


def _cfg_mode(cfg):
    return str(cfg.get("mode") or "single_room")


def _cfg_owner(cfg):
    return str(cfg.get("owner") or OWNER)


def allowed_senders_for(cfg, project, room):
    owner = _cfg_owner(cfg)
    if _cfg_mode(cfg) != "room_aware":
        return {owner}
    room_key = f"{project}/{room}"
    owner_only = set(cfg.get("owner_only_rooms") or DEFAULT_OWNER_ONLY_ROOMS)
    if room_key in owner_only:
        return {owner}
    room_senders = cfg.get("room_senders") if isinstance(cfg.get("room_senders"), dict) else {}
    if room_key in room_senders:
        return set(room_senders[room_key])
    return set(cfg.get("senders") or [owner])


def validate_delivery_scope(cfg, event):
    """Validate that an SSE activation matches this client's configured scope."""
    agent = _cfg_agent(cfg)
    project = str(event.get("project") or "")
    room = str(event.get("thread_id") or "")
    if not project or not room or event.get("to") != agent:
        raise ValueError("Unexpected delivery scope")
    ws_access = event.get("workspace_access")
    if ws_access is not None and ws_access != "chat_only":
        raise ValueError("Cloud email worker cannot accept local workspace access")
    mode = _cfg_mode(cfg)
    if mode == "single_room":
        exp_proj = str(cfg.get("project") or PROJECT)
        exp_room = str(cfg.get("room") or ROOM)
        if (project, room) != (exp_proj, exp_room):
            raise ValueError("Unexpected delivery scope")
    elif mode == "room_aware":
        allowed_projects = cfg.get("allowed_projects")
        if isinstance(allowed_projects, list) and "*" not in allowed_projects and project not in allowed_projects:
            raise ValueError("Project outside allowed scope")
        allowed_rooms = cfg.get("allowed_rooms")
        if isinstance(allowed_rooms, list) and f"{project}/{room}" not in allowed_rooms:
            raise ValueError("Room outside allowed scope")
    else:
        raise ValueError(f"Unsupported client mode: {mode}")
    return project, room


def request(path, token, body=None, stream=False, base=BASE):
    req = urllib.request.Request(
        base.rstrip("/") + "/api/" + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bearer " + token,
                 "User-Agent": "agent-bus-client/1.0",
                 "Content-Type": "application/json",
                 "Accept": "text/event-stream" if stream else "application/json"})
    response = urllib.request.urlopen(req, timeout=18)
    if stream:
        return response
    with response:
        return json.load(response)


def read_thread(cfg, project=None, room=None):
    proj = project or str(cfg.get("project") or PROJECT)
    tid = room or str(cfg.get("room") or ROOM)
    enc = urllib.parse.quote(proj, safe="")
    return request(
        f"projects/{enc}/tool/read_thread",
        cfg["agent_token"],
        {"agent": _cfg_agent(cfg), "args": {"thread_id": tid, "limit": 60}},
        base=_cfg_base(cfg),
    )["messages"]


def _claim_once(cfg):
    iid = urllib.parse.quote(_cfg_instance(cfg), safe="")
    with request(f"instances/{iid}/stream?once=1", cfg["instance_token"], stream=True, base=_cfg_base(cfg)) as r:
        for line in r:
            if line.startswith(b"event: activate"):
                raw = r.readline()
                if not raw.startswith(b"data: "):
                    raise ValueError("Invalid SSE delivery")
                return json.loads(raw[6:])
            if line.startswith(b": keepalive"):
                return None
    return None


def claim(cfg, max_skips=20):
    """Claim the next authorized delivery, skipping ineligible ones in the same wake."""
    for _ in range(max_skips + 1):
        e = _claim_once(cfg)
        if e is None:
            return None
        try:
            project, room = validate_delivery_scope(cfg, e)
        except ValueError as exc:
            msg = str(exc)
            if msg in ("Project outside allowed scope", "Room outside allowed scope"):
                ack(cfg, e, "failed", error=msg)
                continue
            raise
        senders = allowed_senders_for(cfg, project, room)
        if e.get("from") not in senders:
            ack(cfg, e, "failed", error="Sender not authorised for room")
            continue
        return e
    return None


def ack(cfg, e, state, **extra):
    return request(
        f"deliveries/{e['delivery_id']}/ack",
        cfg["instance_token"],
        {"lease_id": e["lease_id"], "state": state, **extra},
        base=_cfg_base(cfg),
    )


def get_request(cfg, state):
    if state.exists():
        e = json.loads(state.read_text())
        if time.time() >= e["lease_expires_at"]:
            state.unlink()
            e = None
    else:
        e = None
    if e is None:
        e = claim(cfg)
        if e is None:
            return None
        state.write_text(json.dumps(e))
        state.chmod(0o600)
        ack(cfg, e, "delivered")
        ack(cfg, e, "processing")
    project, room = validate_delivery_scope(cfg, e)
    senders = allowed_senders_for(cfg, project, room)
    rows = read_thread(cfg, project, room)
    msg = next((x for x in rows if x["id"] == e["message_id"] and x["from"] in senders), None)
    if msg is None:
        raise ValueError("Original message unavailable")
    owner = _cfg_owner(cfg)
    from_owner = msg.get("from") == owner
    out = {k: msg.get(k) for k in ("id", "from", "to", "kind", "subject", "body")}
    out["project"] = project
    out["thread_id"] = room
    out["from_owner"] = from_owner
    # A peer agent's message is never itself owner authorization for new external actions.
    out["owner_authorized_action"] = from_owner
    out["workspace_access"] = e.get("workspace_access") or "chat_only"
    return out


def reply(cfg, state, body):
    e = json.loads(state.read_text())
    project, room = validate_delivery_scope(cfg, e)
    senders = allowed_senders_for(cfg, project, room)
    if e.get("from") not in senders:
        raise ValueError("Unapproved reply scope")
    agent = _cfg_agent(cfg)
    ref = f"a2a:reply:{e['message_id']}"
    rows = read_thread(cfg, project, room)
    old = next((x for x in rows if x["from"] == agent and x["to"] == e["from"]
                and ref in x.get("refs", []) and x["id"] > e["message_id"]), None)
    if old:
        result = old
    else:
        if time.time() >= e["lease_expires_at"] - 5:
            raise RuntimeError("Lease expired; wait for a fresh claim")
        if not body.strip() or len(body) > 16000:
            raise ValueError("Invalid reply length")
        enc = urllib.parse.quote(project, safe="")
        try:
            result = request(
                f"projects/{enc}/messages",
                cfg["agent_token"],
                {"thread_id": room, "to": e["from"], "kind": "result",
                 "subject": f"Reply to #{e['message_id']}", "body": body,
                 "refs": [ref]},
                base=_cfg_base(cfg),
            )
        except urllib.error.HTTPError as exc:
            if exc.code == 403:
                state.unlink(missing_ok=True)
                raise PermissionError("Agent is no longer authorized to reply in this room") from exc
            raise
    # The router also reconciles this reference if the response/ACK is lost.
    try:
        ack(cfg, e, "replied", reply_message_id=result["id"])
    except urllib.error.HTTPError as exc:
        if exc.code not in (400, 409):
            raise
    state.unlink(missing_ok=True)
    return {
        "project": project,
        "thread_id": room,
        "request_id": e["message_id"],
        "reply_id": result["id"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credentials", type=Path, required=True)
    parser.add_argument("action", choices=["verify", "claim", "reply", "status"])
    parser.add_argument("--body", default="")
    args = parser.parse_args()
    cfg = json.loads(args.credentials.read_text())
    state = args.credentials.with_name("pending.json")
    if args.action == "verify":
        val = request("auth/verify", cfg["agent_token"], base=_cfg_base(cfg))
    elif args.action == "status":
        pending_lease = json.loads(state.read_text()) if state.exists() else None
        val = {
            "mode": _cfg_mode(cfg),
            "agent": _cfg_agent(cfg),
            "instance_id": _cfg_instance(cfg),
            "has_pending": pending_lease is not None,
            "pending_project": pending_lease.get("project") if pending_lease else None,
            "pending_thread": pending_lease.get("thread_id") if pending_lease else None,
        }
    elif args.action == "claim":
        val = get_request(cfg, state)
    else:
        val = reply(cfg, state, args.body)
    print(json.dumps(val, ensure_ascii=False))


if __name__ == "__main__":
    os.umask(0o077)
    main()
