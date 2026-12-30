"""Tests for resilient jobs, single-writer serialization, error classes, sweeper, app-chats, and SSE."""

from __future__ import annotations

import time

from tests_v3.conftest import bearer


def test_job_lifecycle_single_writer_and_error_recovery(hub) -> None:
    c = hub["client"]
    h = hub["admin_headers"]
    svc = hub["svc"]

    host = c.post("/api/v2/hosts", json={"host_id": "mac", "max_mode": "read_write"}, headers=h).json()
    c.post(
        "/api/v2/hosts/mac/workspaces",
        json={"max_mode": "read_write", "workspaces": [{"slug": "code", "name": "Code", "available": True, "max_mode": "read_write"}]},
        headers=bearer(host["token"]),
    )
    c.post(
        "/api/v2/projects",
        json={"slug": "code", "default_team": ["neon", "codex"], "workspace_auth": {"neon": "read_write", "codex": "read_write"}},
        headers=h,
    )
    w_neon = c.post("/api/v2/workers", json={"worker_id": "neon@mac", "agent_id": "neon", "host_id": "mac"}, headers=h).json()
    w_codex = c.post("/api/v2/workers", json={"worker_id": "codex@mac", "agent_id": "codex", "host_id": "mac"}, headers=h).json()
    wn_h = bearer(w_neon["token"])
    wc_h = bearer(w_codex["token"])

    chat = c.post("/api/v2/chats", json={"project_id": "code", "title": "Build"}, headers=h).json()["chat"]
    cid = chat["chat_id"]
    c.post(f"/api/v2/chats/{cid}/messages", json={"to": ["neon", "codex"], "body": "Run suite"}, headers=h)

    # Single-writer: neon claims read_write; codex cannot claim concurrent read_write on same project
    j1 = c.post("/api/v2/workers/neon@mac/claim", headers=wn_h).json()["job"]
    assert j1["workspace_access"] == "read_write"
    assert j1["run_timeout_sec"] == 1800
    assert c.post("/api/v2/workers/codex@mac/claim", headers=wc_h).json()["job"] is None

    # Lease heartbeat transitions claimed -> running and extends lease
    hb = c.post(
        f"/api/v2/jobs/{j1['job_id']}/heartbeat",
        json={"worker_id": "neon@mac", "lease_token": j1["lease_token"], "state": "running", "progress_note": "compiling"},
        headers=wn_h,
    )
    assert hb.status_code == 200
    assert hb.json()["state"] == "running"

    # Mid-run timeout NEVER blind auto-retries and posts ONE thread system_event
    tf = c.post(
        f"/api/v2/jobs/{j1['job_id']}/fail",
        json={"worker_id": "neon@mac", "lease_token": j1["lease_token"], "error_class": "timeout", "error_message": "exceeded 1800s"},
        headers=wn_h,
    )
    assert tf.status_code == 200
    assert tf.json()["job"]["state"] == "timed_out"
    msgs = c.get(f"/api/v2/chats/{cid}/messages", headers=h).json()["messages"]
    assert any(m["kind"] == "system_event" and "timed out" in m["body"].lower() for m in msgs)

    # Owner manual retry creates fresh queued job
    retried = c.post(f"/api/v2/jobs/{j1['job_id']}/retry", headers=h)
    assert retried.status_code == 200
    assert retried.json()["job"]["retry_of_job_id"] == j1["job_id"]

    # Now codex can claim its job; test rate_limited deferral + auth_required fast-fail
    j2 = c.post("/api/v2/workers/codex@mac/claim", headers=wc_h).json()["job"]
    assert j2 is not None
    rl = c.post(
        f"/api/v2/jobs/{j2['job_id']}/fail",
        json={"worker_id": "codex@mac", "lease_token": j2["lease_token"], "error_class": "rate_limited", "retry_after": time.time() - 1},
        headers=wc_h,
    )
    assert rl.json()["job"]["state"] == "deferred"
    # Sweeper promotes due deferred job back to queued
    swept = svc.jobs.sweep_jobs()
    assert swept["promoted"] == 1

    # Transient pre-execution retries silently without system_event
    c.post(f"/api/v2/jobs/{retried.json()['job']['job_id']}/cancel", json={"reason": "skip"}, headers=h)
    j3 = c.post("/api/v2/workers/codex@mac/claim", headers=wc_h).json()["job"]
    before_sys = sum(1 for m in c.get(f"/api/v2/chats/{cid}/messages", headers=h).json()["messages"] if m["kind"] == "system_event")
    tr = c.post(
        f"/api/v2/jobs/{j3['job_id']}/fail",
        json={"worker_id": "codex@mac", "lease_token": j3["lease_token"], "error_class": "transient", "pre_execution": True},
        headers=wc_h,
    )
    assert tr.json()["job"]["state"] == "deferred"
    after_sys = sum(1 for m in c.get(f"/api/v2/chats/{cid}/messages", headers=h).json()["messages"] if m["kind"] == "system_event")
    assert before_sys == after_sys

    # Complete auth_required fast-fail flags worker
    c.post(f"/api/v2/jobs/{j3['job_id']}/cancel", json={"reason": "cleanup"}, headers=h)
    c.post(f"/api/v2/chats/{cid}/messages", json={"to": ["codex"], "body": "Try again"}, headers=h)
    j4 = c.post("/api/v2/workers/codex@mac/claim", headers=wc_h).json()["job"]
    ar = c.post(
        f"/api/v2/jobs/{j4['job_id']}/fail",
        json={"worker_id": "codex@mac", "lease_token": j4["lease_token"], "error_class": "auth_required", "error_message": "403 oauth"},
        headers=wc_h,
    )
    assert ar.json()["job"]["state"] == "failed"
    w_codex_state = next(w for w in c.get("/api/v2/workers", headers=h).json()["workers"] if w["worker_id"] == "codex@mac")
    assert w_codex_state["auth_required"] is True
    # auth_required worker cannot claim new jobs
    assert c.post("/api/v2/workers/codex@mac/claim", headers=wc_h).json()["job"] is None


def test_sweeper_running_timeout_and_host_app_chats_and_sse(hub) -> None:
    c = hub["client"]
    h = hub["admin_headers"]
    svc = hub["svc"]

    host = c.post("/api/v2/hosts", json={"host_id": "mac", "max_mode": "read_only"}, headers=h).json()
    host_h = bearer(host["token"])
    # App chats sync + owner command queue
    assert c.post("/api/v2/hosts/mac/app-chats", json={"apps": {"codex": [{"app": "codex", "id": "t1", "title": "Chat 1"}]}}, headers=host_h).status_code == 200
    assert c.get("/api/v2/host/app-chats", headers=h).json()["hosts"][0]["data"]["apps"]["codex"][0]["id"] == "t1"
    cmd = c.post("/api/v2/host/commands", json={"host_id": "mac", "app": "codex", "action": "refresh"}, headers=h).json()["command"]
    polled = c.post("/api/v2/hosts/mac/commands/poll", headers=host_h).json()["command"]
    assert polled["command_id"] == cmd["command_id"]
    done = c.post(f"/api/v2/hosts/mac/commands/{cmd['command_id']}/result", json={"ok": True, "result": {"count": 1}}, headers=host_h).json()["command"]
    assert done["state"] == "succeeded"

    # Worker SSE once=1 delivers queued job & sweeper times out expired running job
    w_neon = c.post("/api/v2/workers", json={"worker_id": "neon@mac", "agent_id": "neon", "host_id": "mac"}, headers=h).json()
    chat = c.post("/api/v2/chats", json={"title": "SSE", "membership_mode": "custom", "participants": ["neon"]}, headers=h).json()["chat"]
    c.post(f"/api/v2/chats/{chat['chat_id']}/messages", json={"to": ["neon"], "body": "Ping"}, headers=h)

    with c.stream("GET", "/api/v2/workers/neon@mac/stream?once=1&timeout_sec=1.0", headers=bearer(w_neon["token"])) as resp:
        text = "".join(resp.iter_text())
    assert "event: job" in text

    jobs = c.get(f"/api/v2/jobs?chat_id={chat['chat_id']}", headers=h).json()["jobs"]
    jid = jobs[0]["job_id"]
    with svc.store.write_tx() as conn:
        conn.execute("UPDATE jobs SET state = 'running', started_at = ?, lease_expires_at = ? WHERE job_id = ?", (time.time() - 5000, time.time() - 10, jid))
    res = svc.jobs.sweep_jobs()
    assert res["timed_out"] == 1
    assert c.get(f"/api/v2/jobs/{jid}", headers=h).json()["job"]["state"] == "timed_out"

    # Replay SSE events with least-privilege filtering for non-member claude
    claude_h = bearer(hub["agent_tokens"]["claude"])
    with c.stream("GET", "/api/v2/events/stream?last_event_id=0&timeout_sec=0.2", headers=claude_h) as resp:
        claude_sse = "".join(resp.iter_text())
    assert chat["chat_id"] not in claude_sse
