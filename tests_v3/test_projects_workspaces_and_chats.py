"""Tests for hosts, decoupled permissions, downgrade revocation, chat moves, context reset, and locks."""

from __future__ import annotations

from tests_v3.conftest import bearer


def test_host_ceiling_downgrade_revokes_active_and_clamps_queued(hub) -> None:
    c = hub["client"]
    h = hub["admin_headers"]

    host = c.post("/api/v2/hosts", json={"host_id": "mac", "max_mode": "read_write"}, headers=h).json()
    host_h = bearer(host["token"])
    c.post(
        "/api/v2/hosts/mac/workspaces",
        json={"max_mode": "read_write", "workspaces": [{"slug": "repo", "name": "Repo", "available": True, "max_mode": "read_write"}]},
        headers=host_h,
    )
    proj = c.post(
        "/api/v2/projects",
        json={"slug": "repo", "default_team": ["neon", "codex"], "workspace_auth": {"neon": "read_write", "codex": "read_write"}},
        headers=h,
    ).json()["project"]
    assert proj["effective_workspace_auth"] == {"neon": "read_write", "codex": "read_write"}

    w_neon = c.post("/api/v2/workers", json={"worker_id": "neon@mac", "agent_id": "neon", "host_id": "mac"}, headers=h).json()
    chat = c.post("/api/v2/chats", json={"project_id": "repo", "title": "RW Test"}, headers=h).json()["chat"]
    c.post(f"/api/v2/chats/{chat['chat_id']}/messages", json={"to": ["neon", "codex"], "body": "Edit file"}, headers=h)

    # Neon claims read_write job
    job_neon = c.post("/api/v2/workers/neon@mac/claim", headers=bearer(w_neon["token"])).json()["job"]
    assert job_neon["workspace_access"] == "read_write"

    # Lower host ceiling to read_only -> active neon read_write job cancelled, queued codex job clamped to read_only
    c.post(
        "/api/v2/hosts/mac/workspaces",
        json={"max_mode": "read_only", "workspaces": [{"slug": "repo", "name": "Repo", "available": True, "max_mode": "read_only"}]},
        headers=host_h,
    )
    assert c.get(f"/api/v2/jobs/{job_neon['job_id']}", headers=h).json()["job"]["state"] == "cancelled"
    codex_jobs = c.get("/api/v2/jobs?agent_id=codex", headers=h).json()["jobs"]
    assert codex_jobs[0]["workspace_access_cap"] == "read_only"


def test_decoupled_team_move_chat_and_locks(hub) -> None:
    c = hub["client"]
    h = hub["admin_headers"]
    neon_h = bearer(hub["agent_tokens"]["neon"])

    host = c.post("/api/v2/hosts", json={"host_id": "mac", "max_mode": "read_only"}, headers=h).json()
    c.post(
        "/api/v2/hosts/mac/workspaces",
        json={"max_mode": "read_only", "workspaces": [{"slug": "times-arrow", "name": "TimesArrow", "available": True}]},
        headers=bearer(host["token"]),
    )
    proj = c.post(
        "/api/v2/projects",
        json={"slug": "times-arrow", "default_team": [], "workspace_auth": {"neon": "read_only"}},
        headers=h,
    ).json()["project"]
    assert proj["default_team"] == []
    assert proj["workspace_auth"] == {"neon": "read_only"}

    # Cloud agent 'dot' is always clamped to chat_only
    p2 = c.patch(
        "/api/v2/projects/times-arrow",
        json={"default_team": ["neon", "dot"], "workspace_auth": {"neon": "read_only", "dot": "read_only"}},
        headers=h,
    ).json()["project"]
    assert p2["workspace_auth"]["dot"] == "chat_only"

    # Standalone chat moved into project bumps session_epoch
    chat = c.post(
        "/api/v2/chats",
        json={"title": "Standalone", "membership_mode": "custom", "participants": ["neon"]},
        headers=h,
    ).json()["chat"]
    assert chat["project_id"] is None
    moved = c.patch(f"/api/v2/chats/{chat['chat_id']}", json={"project_id": "times-arrow"}, headers=h).json()["chat"]
    assert moved["project_id"] == "times-arrow"
    assert moved["session_epochs"]["neon"] == 1

    # Context reset bumps session_epoch again
    rst = c.post(f"/api/v2/chats/{chat['chat_id']}/reset-context", json={"agent_id": "neon"}, headers=h).json()
    assert rst["session_epochs"]["neon"] == 2

    # Advisory locks: conflict 409, agent cannot force-unlock 403, owner can force-unlock
    lk = c.post("/api/v2/projects/times-arrow/locks", json={"resource": "./paper.tex", "reason": "editing"}, headers=neon_h)
    assert lk.status_code == 200
    assert lk.json()["lock"]["resource"] == "paper.tex"
    claude_h = bearer(hub["agent_tokens"]["claude"])
    c.patch("/api/v2/projects/times-arrow", json={"default_team": ["neon", "dot", "claude"]}, headers=h)
    assert c.post("/api/v2/projects/times-arrow/locks", json={"resource": "paper.tex"}, headers=claude_h).status_code == 409
    assert c.delete("/api/v2/projects/times-arrow/locks/paper.tex?force=true", headers=claude_h).status_code == 403
    assert c.delete("/api/v2/projects/times-arrow/locks/paper.tex?force=true", headers=h).status_code == 200
