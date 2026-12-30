"""Tests for auth-before-validation, strict canonical IDs, room-scoped 400 hints, and least-privilege reads."""

from __future__ import annotations

from tests_v3.conftest import bearer


def test_auth_before_validation_and_room_scoped_hints(hub) -> None:
    c = hub["client"]
    h = hub["admin_headers"]
    neon_h = bearer(hub["agent_tokens"]["neon"])
    claude_h = bearer(hub["agent_tokens"]["claude"])

    # Chat only has neon (codex and dot are NOT in this room)
    chat = c.post(
        "/api/v2/chats",
        json={"title": "Neon Room", "membership_mode": "custom", "participants": ["neon"]},
        headers=h,
    ).json()["chat"]
    cid = chat["chat_id"]

    # Unauth -> 401
    assert c.post(f"/api/v2/chats/{cid}/messages", json={"to": ["gemini"], "body": "hi"}).status_code == 401

    # Non-member agent posting invalid recipient MUST get 403 with zero metadata (NOT 400 hints!)
    r_403 = c.post(f"/api/v2/chats/{cid}/messages", json={"to": ["gemini"], "body": "hi"}, headers=claude_h)
    assert r_403.status_code == 403
    assert "allowed_recipients" not in r_403.json().get("error", {})
    assert "suggestions" not in r_403.json().get("error", {})

    # Member sending alias "gemini" gets 400 with suggestion -> neon (and NO DB write)
    r_alias = c.post(f"/api/v2/chats/{cid}/messages", json={"to": ["gemini"], "body": "hi"}, headers=neon_h)
    assert r_alias.status_code == 400
    err = r_alias.json()["error"]
    assert err["suggestions"] == {"gemini": "neon"}
    allowed_ids = {item["id"] for item in err["allowed_recipients"]}
    assert allowed_ids == {"neon", "deepak"}

    # Member sending alias "emmy" (which maps to non-room agent "dot") must NOT leak "dot"!
    r_nonroom_alias = c.post(f"/api/v2/chats/{cid}/messages", json={"to": ["emmy"], "body": "hi"}, headers=neon_h)
    assert r_nonroom_alias.status_code == 400
    assert r_nonroom_alias.json()["error"]["suggestions"] == {}
    assert "dot" not in {item["id"] for item in r_nonroom_alias.json()["error"]["allowed_recipients"]}

    # Member targeting non-room canonical agent "codex" fails 400 with no DB write
    r_nonroom = c.post(f"/api/v2/chats/{cid}/messages", json={"to": ["codex"], "body": "hi"}, headers=neon_h)
    assert r_nonroom.status_code == 400
    msgs = c.get(f"/api/v2/chats/{cid}/messages", headers=h).json()["messages"]
    assert msgs == []

    # Valid canonical post succeeds atomically and returns delivery receipt
    r_ok = c.post(f"/api/v2/chats/{cid}/messages", json={"to": ["neon"], "body": "Hello canon"}, headers=h)
    assert r_ok.status_code == 200
    assert r_ok.json()["delivery"]["enqueued"][0]["agent_id"] == "neon"
    assert r_ok.json()["delivery"]["offline"] == ["neon"]


def test_least_privilege_reads_and_fts5_search(hub) -> None:
    c = hub["client"]
    h = hub["admin_headers"]
    neon_h = bearer(hub["agent_tokens"]["neon"])
    claude_h = bearer(hub["agent_tokens"]["claude"])

    host = c.post("/api/v2/hosts", json={"host_id": "mac-1", "max_mode": "read_write"}, headers=h).json()
    c.post(
        "/api/v2/hosts/mac-1/workspaces",
        json={"max_mode": "read_write", "workspaces": [{"slug": "proj-a", "name": "A"}, {"slug": "proj-b", "name": "B"}]},
        headers=bearer(host["token"]),
    )
    c.post("/api/v2/projects", json={"slug": "proj-a", "default_team": ["neon"]}, headers=h)
    c.post("/api/v2/projects", json={"slug": "proj-b", "default_team": ["claude"]}, headers=h)

    chat_a = c.post("/api/v2/chats", json={"project_id": "proj-a", "title": "A Chat"}, headers=h).json()["chat"]
    chat_b = c.post("/api/v2/chats", json={"project_id": "proj-b", "title": "B Chat"}, headers=h).json()["chat"]
    c.post(f"/api/v2/chats/{chat_a['chat_id']}/messages", json={"body": "Secret alpha quantumtoken"}, headers=h)
    c.post(f"/api/v2/chats/{chat_b['chat_id']}/messages", json={"body": "Secret beta quantumtoken"}, headers=h)

    # Neon sees ONLY proj-a, chat_a, and proj-a FTS5 results
    assert [p["project_id"] for p in c.get("/api/v2/projects", headers=neon_h).json()["projects"]] == ["proj-a"]
    assert c.get("/api/v2/projects/proj-b", headers=neon_h).status_code == 403
    assert [ch["chat_id"] for ch in c.get("/api/v2/chats", headers=neon_h).json()["chats"]] == [chat_a["chat_id"]]
    assert c.get(f"/api/v2/chats/{chat_b['chat_id']}", headers=neon_h).status_code == 403
    assert c.get(f"/api/v2/chats/{chat_b['chat_id']}/messages", headers=neon_h).status_code == 403

    neon_hits = c.get("/api/v2/search?q=quantumtoken", headers=neon_h).json()["results"]
    assert [m["chat_id"] for m in neon_hits] == [chat_a["chat_id"]]

    claude_hits = c.get("/api/v2/search?q=quantumtoken", headers=claude_h).json()["results"]
    assert [m["chat_id"] for m in claude_hits] == [chat_b["chat_id"]]

    owner_hits = c.get("/api/v2/search?q=quantumtoken", headers=h).json()["results"]
    assert len(owner_hits) == 2

    # Telemetry and host app-chats are strictly owner-only
    assert c.get("/api/v2/telemetry", headers=neon_h).status_code == 403
    assert c.get("/api/v2/host/app-chats", headers=neon_h).status_code == 403
