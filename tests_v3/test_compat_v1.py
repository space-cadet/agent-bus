"""Tests for the thin v1 compatibility shim (agent_hub/server/compat_v1.py)."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from fastapi.testclient import TestClient

from agent_hub.server.api import create_app
from agent_hub.server.config import ServerConfig
from tests_v3.conftest import bearer


def test_compat_v1_auth_pairing_devices_and_tokens(hub) -> None:
    c = hub["client"]
    h = hub["admin_headers"]
    neon_h = bearer(hub["agent_tokens"]["neon"])

    info = c.get("/api/server-info")
    assert info.status_code == 200
    assert info.json()["pairing_enabled"] is True

    # Cookie login + CSRF check using legacy X-Agent-Bus-Hub header
    login = c.post("/api/login", json={"token": hub["admin_token"]})
    assert login.status_code == 200
    assert "agenthub_session" in login.cookies
    assert c.get("/api/auth/verify").json() == {"ok": True, "role": "admin"}
    assert c.post("/api/pairing-code", json={}).status_code == 403
    pair = c.post("/api/pairing-code", json={}, headers={"X-Agent-Bus-Hub": "1"})
    assert pair.status_code == 200
    code = pair.json()["code"]
    assert pair.json()["pairUrl"].startswith("agentbus://pair?")

    # Device registration returns legacy deviceKey + serverUrl
    reg = c.post(
        "/api/devices/register",
        json={"id": "android-test-1", "name": "Pixel", "platform": "android", "version": "15", "pairCode": code},
    )
    assert reg.status_code == 200
    dev_key = reg.json()["deviceKey"]
    assert reg.json()["serverUrl"] == "https://example.test/agent-hub"
    assert any(d["id"] == "android-test-1" for d in c.get("/api/devices", headers=h).json()["devices"])
    assert c.get("/api/overview", headers=bearer(dev_key)).status_code == 200
    assert c.delete("/api/devices?id=android-test-1", headers=h).json() == {"ok": True, "removed": "android-test-1"}
    assert c.get("/api/overview", headers=bearer(dev_key)).status_code == 401

    # Agent tokens CRUD (admin only)
    assert c.get("/api/agent-tokens", headers=neon_h).status_code == 403
    created = c.post("/api/agent-tokens", json={"agent": "codex", "name": "codex-v1"}, headers=h)
    assert created.status_code == 201
    cid = created.json()["token"]["id"]
    assert any(t["id"] == cid for t in c.get("/api/agent-tokens", headers=h).json()["tokens"])
    assert c.delete(f"/api/agent-tokens?id={cid}", headers=h).json() == {"ok": True}

    # Logout clears session cookie
    assert c.post("/api/logout", headers={"X-Agent-Bus-Hub": "1"}).status_code == 200
    assert c.get("/api/auth/verify").status_code == 401


def test_compat_v1_catalog_projects_board_messages_overview_and_locks(hub) -> None:
    c = hub["client"]
    h = hub["admin_headers"]
    neon_h = bearer(hub["agent_tokens"]["neon"])
    claude_h = bearer(hub["agent_tokens"]["claude"])

    host = c.post("/api/v2/hosts", json={"host_id": "mac", "label": "Mac", "max_mode": "read_write"}, headers=h).json()
    host_h = bearer(host["token"])
    c.post(
        "/api/v2/hosts/mac/workspaces",
        json={
            "label": "Mac",
            "max_mode": "read_write",
            "workspaces": [{"slug": "repo", "name": "Repo", "root_label": "code", "available": True, "max_mode": "read_write", "indicators": ["has_git"]}],
        },
        headers=host_h,
    )
    w_neon = c.post("/api/v2/workers", json={"worker_id": "neon@mac", "agent_id": "neon", "host_id": "mac"}, headers=h).json()
    c.post(
        "/api/v2/workers/neon@mac/heartbeat",
        json={
            "state": "busy",
            "telemetry": {
                "default_model": "gemini-2.5-pro",
                "activity": {"project_id": "repo", "chat_id": "c1", "sender_id": "deepak", "workspace_access": "read_only"},
                "last_turn": {"project_id": "repo", "chat_id": "c1", "model": "gemini-2.5-pro", "status": "ok", "duration_sec": 12.5},
            },
        },
        headers=bearer(w_neon["token"]),
    )

    cat = c.get("/api/catalog", headers=h).json()
    assert cat["discovered"][0]["indicators"] == {"has_git": True}
    assert cat["discovered"][0]["registered"] is False

    # Register, patch, list projects
    reg = c.post(
        "/api/projects/register",
        json={"slug": "repo", "host": "mac", "kind": "workspace", "title": "Repo", "default_team": ["neon", "codex"], "workspace_auth": {"neon": "read_only"}},
        headers=h,
    )
    assert reg.status_code == 201
    assert reg.json()["registered"] is True
    assert reg.json()["indicators"] == {"has_git": True}
    assert c.patch("/api/projects/repo", json={"title": "Repo v3"}, headers=h).json()["title"] == "Repo v3"
    assert [p["slug"] for p in c.get("/api/projects", headers=neon_h).json()["projects"]] == ["repo"]
    assert c.get("/api/projects", headers=claude_h).json()["projects"] == []

    # Threads & policy
    th = c.post(
        "/api/projects/repo/threads",
        json={"title": "Design Review", "membership": "inherit", "autonomy": "auto"},
        headers=h,
    )
    assert th.status_code == 201
    tid = th.json()["thread_id"]
    pol = c.get(f"/api/projects/repo/threads/{tid}/policy", headers=neon_h).json()
    assert pol["membership"] == "inherit"
    pol2 = c.patch(
        f"/api/projects/repo/threads/{tid}/policy",
        json={"membership": "custom", "participants": ["neon", "codex"], "max_a2a_hops": 4},
        headers=h,
    ).json()
    assert pol2["membership"] == "custom" and pol2["max_a2a_hops"] == 4

    # Human auto-create thread + message + integer id + deliveries on board
    auto_msg = c.post(
        "/api/projects/repo/messages",
        json={"thread_id": "general", "to": "neon", "kind": "handoff", "subject": "Hi", "body": "Check repo"},
        headers=h,
    )
    assert auto_msg.status_code == 200
    assert isinstance(auto_msg.json()["id"], int)
    assert auto_msg.json()["thread_id"] == "general"

    # Non-member agent 403; member invalid recipient returns v1 string error!
    assert c.post("/api/projects/repo/messages", json={"thread_id": "general", "to": "neon", "body": "nope"}, headers=claude_h).status_code == 403
    bad = c.post("/api/projects/repo/messages", json={"thread_id": "general", "to": "gemini", "body": "oops"}, headers=neon_h)
    assert bad.status_code == 400
    assert isinstance(bad.json()["error"], str)
    assert bad.json()["code"] == "invalid_recipients"

    board = c.get("/api/projects/repo/board", headers=h).json()
    assert len(board["messages"]) == 1
    assert board["messages"][0]["deliveries"][0]["agent"] == "neon"
    assert board["messages"][0]["deliveries"][0]["state"] == "queued_offline"
    assert "general" in board["thread_policies"]

    # Overview lifts activity & last_turn onto top-level instance for Android BusCache
    ov = c.get("/api/overview", headers=h).json()
    assert ov["counts"]["projects"] == 1
    assert ov["discovered_count"] == 1
    inst = next(i for i in ov["instances"] if i["instance_id"] == "neon@mac")
    assert inst["activity"]["project"] == "repo"
    assert inst["last_turn"]["status"] == "ok"
    assert "activity" not in (inst["telemetry"] or {})
    assert ov["queued_by_agent"]["neon"] == 1

    # Least-privilege agent overview hides owner-only telemetry/hosts
    neon_ov = c.get("/api/overview", headers=neon_h).json()
    assert neon_ov["instances"] == []
    assert neon_ov["hosts"] == []

    # Locks + force unlock
    c.post("/api/v2/projects/repo/locks", json={"resource": "README.md", "reason": "edit"}, headers=neon_h)
    assert c.post("/api/projects/repo/unlock", json={"resource": "README.md", "force": True}, headers=claude_h).status_code == 403
    assert c.post("/api/projects/repo/unlock", json={"resource": "README.md", "force": True}, headers=h).status_code == 200

    # Events & sessions
    assert len(c.get("/api/projects/repo/events", headers=h).json()["events"]) >= 1
    assert c.get("/api/projects/repo/sessions", headers=h).json()["sessions"] == []

    # Delete project
    assert c.delete("/api/projects/repo", headers=h).json() == {"removed": True, "slug": "repo"}


def test_compat_v1_app_chats_action_and_events_stream(live_hub) -> None:
    import json

    from agent_hub.clients.http import HubClient

    base = live_hub["base_url"]
    admin = HubClient(base, live_hub["admin_token"])
    neon = HubClient(base, live_hub["agent_tokens"]["neon"])

    host = admin.post("/api/v2/hosts", {"host_id": "mac", "max_mode": "read_only"})
    host_client = HubClient(base, host["token"])
    host_client.post(
        "/api/v2/hosts/mac/app-chats",
        {
            "apps": {"codex": [{"app": "codex", "id": "t1", "title": "First", "updated_at": 10.0}]},
            "status": {"codex": {"available": True, "error": "", "count": 1}},
        },
    )

    apps = admin.get("/api/app-chats")
    assert apps["hosts"][0]["chats"][0]["id"] == "t1"
    assert apps["hosts"][0]["status"]["codex"]["available"] is True
    assert apps["hosts"][0]["host_online"] is True

    # Non-owner blocked
    try:
        neon.get("/api/app-chats")
        raise AssertionError("Expected 403")
    except Exception as exc:
        assert getattr(exc, "status_code", None) == 403

    # wait=false returns 202 queued
    enq = admin.post("/api/hosts/mac/app-chats/action", {"app": "codex", "action": "refresh", "wait": False})
    assert enq["state"] == "queued"

    # Sync action completes as state='done' when host responds
    def _complete_host() -> None:
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            polled = host_client.post("/api/v2/hosts/mac/commands/poll", {})
            cmd = polled.get("command")
            if cmd and cmd["command_id"] != enq["id"]:
                host_client.post(
                    f"/api/v2/hosts/mac/commands/{cmd['command_id']}/result",
                    {"ok": True, "result": {"reply": "ok"}},
                )
                return
            if cmd:
                host_client.post(
                    f"/api/v2/hosts/mac/commands/{cmd['command_id']}/result",
                    {"ok": True, "result": {"count": 1}},
                )
            time.sleep(0.05)

    t = threading.Thread(target=_complete_host, daemon=True)
    t.start()
    res = admin.post("/api/hosts/mac/app-chats/action", {"app": "codex", "action": "read", "id": "t1", "timeout": 5})
    t.join(timeout=4.0)
    assert res["state"] == "done"
    assert res["result"]["reply"] == "ok"
    assert admin.get(f"/api/host-commands/{res['id']}")["state"] == "done"

    # Legacy SSE stream emits ready + update
    chat = admin.post("/api/v2/chats", {"title": "Stream", "membership_mode": "custom", "participants": ["neon"]})["chat"]
    seen_events: list[str] = []

    def _post_soon() -> None:
        time.sleep(0.2)
        admin.post(f"/api/v2/chats/{chat['chat_id']}/messages", {"to": ["neon"], "body": "ping"})

    pt = threading.Thread(target=_post_soon, daemon=True)
    pt.start()
    for ev_name, _data in admin.stream_sse("/api/events/stream", params={"timeout_sec": 3.0, "max_events": 1}, timeout=6.0):
        seen_events.append(ev_name)
    pt.join(timeout=2.0)
    assert "update" in seen_events


def test_compat_v1_can_be_disabled(tmp_path: Path) -> None:
    cfg = ServerConfig(
        base_dir=tmp_path / "hub",
        db_path=tmp_path / "hub" / "hub.sqlite",
        enable_compat_v1=False,
        sweeper_interval_sec=60.0,
    )
    app = create_app(cfg)
    tok = app.state.services.auth.ensure_admin_token()
    with TestClient(app) as client:
        assert client.get("/api/overview", headers=bearer(tok)).status_code == 404
        assert client.get("/api/v2/overview", headers=bearer(tok)).status_code == 200
