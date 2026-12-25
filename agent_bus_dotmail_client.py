"""Claim and answer on-demand deliveries in a single authorised Dot room.

The credentials file contains separate scoped agent and instance tokens.
Email is a wake hint only; no mail data enters these requests.
"""
import argparse
import json
import os
import time
import urllib.request
from pathlib import Path

BASE = "https://quantumofgravity.com/agent-bus-api"
PROJECT, ROOM, AGENT = "agent-bus", "emmy-dotmail-test", "dot"
INSTANCE = "dot@cloud:email-v1"
SENDERS = {"deepak"}


def request(path, token, body=None, stream=False):
    req = urllib.request.Request(BASE + "/api/" + path,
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


def read_thread(cfg):
    return request(f"projects/{PROJECT}/tool/read_thread", cfg["agent_token"],
                   {"agent": AGENT, "args": {"thread_id": ROOM, "limit": 60}})["messages"]


def claim(cfg):
    # Only this instance is enrolled for this exact room. No project-default binding.
    with request(f"instances/{INSTANCE}/stream", cfg["instance_token"], stream=True) as r:
        for line in r:
            if line.startswith(b"event: activate"):
                raw = r.readline()
                if not raw.startswith(b"data: "):
                    raise ValueError("Invalid SSE delivery")
                e = json.loads(raw[6:])
                if (e["project"], e["thread_id"], e["to"]) != (PROJECT, ROOM, AGENT):
                    raise ValueError("Unexpected delivery scope")
                if e["from"] not in SENDERS:
                    # No external-agent instruction is authorised by this test.
                    ack(cfg, e, "failed", error="Sender not authorised for test room")
                    return None
                return e
            if line.startswith(b": keepalive"):
                return None
    return None


def ack(cfg, e, state, **extra):
    return request(f"deliveries/{e['delivery_id']}/ack", cfg["instance_token"],
                   {"lease_id": e["lease_id"], "state": state, **extra})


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
    rows = read_thread(cfg)
    msg = next((x for x in rows if x["id"] == e["message_id"] and x["from"] in SENDERS), None)
    if msg is None:
        raise ValueError("Original message unavailable")
    return {k: msg.get(k) for k in ("id", "from", "to", "kind", "subject", "body")}


def reply(cfg, state, body):
    e = json.loads(state.read_text())
    if (e["project"], e["thread_id"], e["from"], e["to"]) != (PROJECT, ROOM, "deepak", AGENT):
        raise ValueError("Unapproved reply scope")
    ref = f"a2a:reply:{e['message_id']}"
    rows = read_thread(cfg)
    old = next((x for x in rows if x["from"] == AGENT and x["to"] == e["from"]
                and ref in x.get("refs", []) and x["id"] > e["message_id"]), None)
    if old:
        result = old
    else:
        if time.time() >= e["lease_expires_at"]-5:
            raise RuntimeError("Lease expired; wait for a fresh claim")
        if not body.strip() or len(body) > 16000:
            raise ValueError("Invalid reply length")
        result = request(f"projects/{PROJECT}/messages", cfg["agent_token"],
                         {"thread_id": ROOM, "to": e["from"], "kind": "result",
                          "subject": f"Reply to #{e['message_id']}", "body": body,
                          "refs": [ref]})
    # The router also reconciles this reference if the response/ACK is lost.
    try:
        ack(cfg, e, "replied", reply_message_id=result["id"])
    except urllib.error.HTTPError as exc:
        if exc.code != 400 and exc.code != 409:
            raise
    state.unlink(missing_ok=True)
    return {"request_id": e["message_id"], "reply_id": result["id"]}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credentials", type=Path, required=True)
    parser.add_argument("action", choices=["verify", "claim", "reply"])
    parser.add_argument("--body", default="")
    args=parser.parse_args()
    cfg=json.loads(args.credentials.read_text())
    state=args.credentials.with_name("pending.json")
    if args.action=="verify":
        val=request("auth/verify",cfg["agent_token"])
    elif args.action=="claim":
        val=get_request(cfg,state)
    else:
        val=reply(cfg,state,args.body)
    print(json.dumps(val,ensure_ascii=False))


if __name__=="__main__":
    os.umask(0o077)
    main()
