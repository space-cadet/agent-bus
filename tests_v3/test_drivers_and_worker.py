"""Tests for pluggable drivers (codex, claude, agy), subprocess isolation, and WorkerRunner."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from agent_hub.clients.http import HubClient
from agent_hub.drivers import (
    AgentDriver,
    AgyDriver,
    ClaudeDriver,
    CodexDriver,
    DriverError,
    DriverTurnRequest,
    DriverTurnResult,
    ExecutionCancelledError,
    SessionState,
    WorkspaceSpec,
    get_driver,
)
from agent_hub.drivers.base import run_subprocess_cancellable
from agent_hub.worker.runner import WorkerRunner
from agent_hub.worker.workspaces import workspace_write_lock


def test_codex_driver_commands_and_parsing(tmp_path: Path) -> None:
    drv = CodexDriver(["/usr/bin/codex", "exec", "--ephemeral", "--sandbox", "read-only", "-"])
    ws = WorkspaceSpec(path=str(tmp_path), mode="read_write")
    argv, fallback = drv.build_command(DriverTurnRequest(prompt="hi", timeout_sec=600, workspace=ws))
    assert "--ephemeral" not in argv
    assert "workspace-write" in argv
    assert "-C" in argv
    assert fallback is None

    res_argv, res_fb = drv.build_command(
        DriverTurnRequest(prompt="hi", timeout_sec=600, workspace=ws, session=SessionState("codex", "thr-1"))
    )
    assert "resume" in res_argv and "thr-1" in res_argv
    assert res_fb == "thr-1"

    raw = "\n".join(
        [
            json.dumps({"type": "thread.started", "thread_id": "thr-99"}),
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "Done!"}}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5, "cached_input_tokens": 2}}),
        ]
    )
    parsed = drv.parse_output(raw)
    assert parsed.text == "Done!"
    assert parsed.session_id == "thr-99"
    assert parsed.usage == {"input_tokens": 10, "output_tokens": 5, "cache_read_tokens": 2, "total_tokens": 15}


def test_claude_driver_commands_errors_and_usage(tmp_path: Path) -> None:
    drv = ClaudeDriver(["/usr/local/bin/claude", "-p", "--no-session-persistence", "--output-format", "stream-json"])
    ws = WorkspaceSpec(path=str(tmp_path), mode="read_write")
    argv, sid = drv.build_command(DriverTurnRequest(prompt="hi", timeout_sec=600, workspace=ws))
    assert "--no-session-persistence" not in argv
    assert "Read,Glob,Grep,Edit,Write" in argv
    assert "acceptEdits" in argv
    assert sid is not None

    ok_raw = "\n".join(
        [
            json.dumps({"type": "system", "subtype": "init", "model": "claude-sonnet-4-6"}),
            json.dumps({"type": "rate_limit_event", "rate_limits": {"five_hour": {"used_percentage": 42, "resets_at": 1900000000}}}),
            json.dumps(
                {
                    "type": "result",
                    "result": "All good",
                    "duration_ms": 1234,
                    "total_cost_usd": 0.0123,
                    "usage": {"input_tokens": 100, "output_tokens": 50, "output_tokens_details": {"thinking_tokens": 20}},
                }
            ),
        ]
    )
    parsed = drv.parse_output(ok_raw, fallback_session_id="s-1")
    assert parsed.text == "All good"
    assert parsed.model == "claude-sonnet-4-6"
    assert parsed.usage["thinking_tokens"] == 20
    assert parsed.usage["cost_usd"] == 0.0123
    assert "five_hour" in parsed.rate_limits

    auth_raw = json.dumps({"type": "result", "is_error": True, "api_error_code": "oauth_not_allowed_for_organization"})
    with pytest.raises(DriverError) as exc_info:
        drv.parse_output(auth_raw)
    assert exc_info.value.error_class == "auth_required"

    rl_raw = "\n".join(
        [
            json.dumps({"type": "rate_limit_event", "rate_limits": {"five_hour": {"used_percentage": 100, "resets_at": 2000000000}}}),
            json.dumps({"type": "result", "is_error": True, "api_error_code": "rate_limit_error", "result": "429"}),
        ]
    )
    with pytest.raises(DriverError) as rl_info:
        drv.parse_output(rl_raw)
    assert rl_info.value.error_class == "rate_limited"
    assert rl_info.value.retry_after == 2000000000.0


def test_agy_driver_dynamic_timeout_and_errors(tmp_path: Path) -> None:
    drv = AgyDriver(["/usr/local/bin/agy", "--no-server", "--sandbox", "--mode", "plan", "--print-timeout", "180s"])
    ws = WorkspaceSpec(path=str(tmp_path), mode="read_write")
    argv, _ = drv.build_command(
        DriverTurnRequest(prompt="edit", timeout_sec=1800, workspace=ws, session=SessionState("agy", "conv-1"))
    )
    pt_idx = argv.index("--print-timeout")
    assert argv[pt_idx + 1] == "1785s"
    assert argv[argv.index("--mode") + 1] == "accept-edits"
    assert "--conversation" in argv and "conv-1" in argv
    assert "NEVER call MCP tools" in drv.workspace_prompt_instructions(ws)

    denied_raw = "\n".join(
        [
            json.dumps({"event": "step_update", "step_update": {"state": "DENIED", "tool_name": "run_command"}}),
            json.dumps({"event": "result", "result": {"conversation_id": "conv-1", "response": ""}}),
        ]
    )
    with pytest.raises(DriverError) as denied_info:
        drv.parse_output(denied_raw)
    assert denied_info.value.error_code == "tool_permission_denied"

    to_raw = json.dumps(
        {
            "event": "result",
            "result": {"conversation_id": "conv-77", "status": "ERROR", "finished_reason": "print_timeout"},
        }
    )
    with pytest.raises(DriverError) as to_info:
        drv.parse_output(to_raw)
    assert to_info.value.error_class == "timeout"
    assert to_info.value.preserve_session is True
    assert get_driver("agy").name == "agy"


def test_subprocess_strips_hub_env_and_cancels_process_group(monkeypatch) -> None:
    monkeypatch.setenv("AGENT_HUB_TOKEN", "secret-hub-tok")
    monkeypatch.setenv("AGENT_BUS_TOKEN", "secret-bus-tok")
    rc, out, _err, _dur = run_subprocess_cancellable(
        [sys.executable, "-c", "import os,json; print(json.dumps({k:v for k,v in os.environ.items() if 'AGENT_' in k}))"],
        "",
        10.0,
    )
    assert rc == 0
    leaked = json.loads(out)
    assert "AGENT_HUB_TOKEN" not in leaked
    assert "AGENT_BUS_TOKEN" not in leaked

    cancel = threading.Event()
    timer = threading.Timer(0.25, cancel.set)
    timer.start()
    try:
        with pytest.raises(ExecutionCancelledError):
            run_subprocess_cancellable([sys.executable, "-c", "import time; time.sleep(30)"], "", 10.0, cancel_event=cancel)
    finally:
        timer.cancel()


def test_workspace_write_lock_excludes_concurrent_acquisition(tmp_path: Path) -> None:
    lock_dir = tmp_path / "locks"
    ws = tmp_path / "repo"
    ws.mkdir()
    cancel = threading.Event()
    entered = threading.Event()
    blocked_err: list[Exception] = []

    def _contender() -> None:
        entered.wait(timeout=2.0)
        try:
            with workspace_write_lock(lock_dir, str(ws), cancel_event=cancel):
                pass
        except ExecutionCancelledError as exc:
            blocked_err.append(exc)

    t = threading.Thread(target=_contender, daemon=True)
    t.start()
    with workspace_write_lock(lock_dir, str(ws)):
        entered.set()
        time.sleep(0.2)
        cancel.set()
        t.join(timeout=2.0)
    assert len(blocked_err) == 1


class _FakeDriver(AgentDriver):
    name = "agy"

    def __init__(self, handler) -> None:
        super().__init__(["/bin/fake"])
        self._handler = handler
        self.calls: list[DriverTurnRequest] = []

    def run_turn(self, req: DriverTurnRequest) -> DriverTurnResult:
        self.calls.append(req)
        return self._handler(req)


def test_worker_runner_e2e_sse_lease_reset_cancel_and_errors(live_hub, tmp_path: Path) -> None:
    base = live_hub["base_url"]
    admin = HubClient(base, live_hub["admin_token"])
    neon_agent = HubClient(base, live_hub["agent_tokens"]["neon"])

    host = admin.post("/api/v2/hosts", {"host_id": "mac", "max_mode": "read_write"})
    host_client = HubClient(base, host["token"])
    repo = tmp_path / "repo"
    repo.mkdir()
    host_client.post(
        "/api/v2/hosts/mac/workspaces",
        {"max_mode": "read_write", "workspaces": [{"slug": "proj", "name": "Proj", "available": True, "max_mode": "read_write"}]},
    )
    ws_file = tmp_path / "workspaces.json"
    ws_file.write_text(
        json.dumps({"host_id": "mac", "max_mode": "read_write", "projects": {"proj": {"path": str(repo), "available": True, "max_mode": "read_write"}}}),
        encoding="utf-8",
    )
    admin.post(
        "/api/v2/projects",
        {"slug": "proj", "default_team": ["neon", "codex"], "workspace_auth": {"neon": "read_only"}},
    )
    w = admin.post("/api/v2/workers", {"worker_id": "neon@mac", "agent_id": "neon", "host_id": "mac"})
    w_client = HubClient(base, w["token"])
    chat = admin.post("/api/v2/chats", {"project_id": "proj", "title": "Main"})["chat"]
    cid = chat["chat_id"]

    # 1. Lease renewal + structured outgoing reply filtering
    behavior: dict[str, Any] = {"mode": "ok"}

    def _handle(req: DriverTurnRequest) -> DriverTurnResult:
        if behavior["mode"] == "ok":
            time.sleep(0.35)
            payload = {
                "reply": "Checked repo cleanly.",
                "messages": [
                    {"to": "codex", "kind": "handoff", "subject": "Review", "body": "Please check"},
                    {"to": "claude", "kind": "note", "body": "Should be filtered out"},
                ],
            }
            return DriverTurnResult(text=json.dumps(payload), session_id=f"sess-{len(driver.calls)}", model="neon-m")
        if behavior["mode"] == "slow_cancel":
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if req.cancel_event and req.cancel_event.is_set():
                    raise ExecutionCancelledError("Cancelled mid-turn")
                time.sleep(0.05)
            return DriverTurnResult(text="should not reach")
        if behavior["mode"] == "timeout":
            raise DriverError("timeout", "print_timeout", "Adapter timed out", preserve_session=True)
        if behavior["mode"] == "rate_limited":
            raise DriverError("rate_limited", "429", "Quota reached", retry_after=time.time() + 120)
        raise DriverError("auth_required", "403", "Token expired")

    driver = _FakeDriver(_handle)
    runner = WorkerRunner(
        {
            "worker_id": "neon@mac",
            "agent_id": "neon",
            "server_url": base,
            "base_dir": str(tmp_path / "base"),
            "workspaces_file": str(ws_file),
            "structured_replies": True,
        },
        driver=driver,
        worker_client=w_client,
        agent_client=neon_agent,
        lease_renew_interval_sec=0.1,
        worker_heartbeat_interval_sec=0.2,
    )

    t = threading.Thread(target=runner.run, daemon=True)
    t.start()
    try:
        # Post first message -> worker claims over SSE, renews lease, posts reply + codex handoff only
        admin.post(f"/api/v2/chats/{cid}/messages", {"to": ["neon"], "body": "Check status"})
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            msgs = admin.get(f"/api/v2/chats/{cid}/messages")["messages"]
            if (
                any(m["sender_id"] == "neon" and m["kind"] == "result" for m in msgs)
                and any(m["sender_id"] == "neon" and m["recipients"] == ["codex"] for m in msgs)
            ):
                break
            time.sleep(0.05)
        msgs = admin.get(f"/api/v2/chats/{cid}/messages")["messages"]
        assert any(m["sender_id"] == "neon" and m["body"] == "Checked repo cleanly." for m in msgs)
        assert any(m["sender_id"] == "neon" and m["recipients"] == ["codex"] for m in msgs)
        assert not any(m["sender_id"] == "neon" and m["recipients"] == ["claude"] for m in msgs)
        assert driver.calls[0].session is None

        # 2. Second message reuses session; after reset-context, session is invalidated
        admin.post(f"/api/v2/chats/{cid}/messages", {"to": ["neon"], "body": "Follow up"})
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and len(driver.calls) < 2:
            time.sleep(0.05)
        assert driver.calls[1].session is not None and driver.calls[1].session.session_id == "sess-1"

        admin.post(f"/api/v2/chats/{cid}/reset-context", {"agent_id": "neon"})
        admin.post(f"/api/v2/chats/{cid}/messages", {"to": ["neon"], "body": "Fresh turn"})
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and len(driver.calls) < 3:
            time.sleep(0.05)
        assert driver.calls[2].session is None

        # 3. Mid-flight cancel stops running job cleanly
        behavior["mode"] = "slow_cancel"
        r_cancel = admin.post(f"/api/v2/chats/{cid}/messages", {"to": ["neon"], "body": "Long job"})
        c_jid = r_cancel["delivery"]["enqueued"][0]["job_id"]
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if admin.get(f"/api/v2/jobs/{c_jid}")["job"]["state"] == "running":
                break
            time.sleep(0.05)
        admin.post(f"/api/v2/jobs/{c_jid}/cancel", {"reason": "user stop"})
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if admin.get(f"/api/v2/jobs/{c_jid}")["job"]["state"] == "cancelled" and runner._active_count() == 0:
                break
            time.sleep(0.05)
        assert admin.get(f"/api/v2/jobs/{c_jid}")["job"]["state"] == "cancelled"

        # 4. Timeout -> timed_out with session preserved; rate_limited -> deferred
        behavior["mode"] = "timeout"
        r_to = admin.post(f"/api/v2/chats/{cid}/messages", {"to": ["neon"], "body": "Trigger timeout"})
        t_jid = r_to["delivery"]["enqueued"][0]["job_id"]
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if admin.get(f"/api/v2/jobs/{t_jid}")["job"]["state"] == "timed_out":
                break
            time.sleep(0.05)
        assert admin.get(f"/api/v2/jobs/{t_jid}")["job"]["state"] == "timed_out"

        behavior["mode"] = "rate_limited"
        r_rl = admin.post(f"/api/v2/chats/{cid}/messages", {"to": ["neon"], "body": "Trigger 429"})
        rl_jid = r_rl["delivery"]["enqueued"][0]["job_id"]
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if admin.get(f"/api/v2/jobs/{rl_jid}")["job"]["state"] == "deferred":
                break
            time.sleep(0.05)
        assert admin.get(f"/api/v2/jobs/{rl_jid}")["job"]["state"] == "deferred"

        # 5. Auth failure latches auth_required on worker
        behavior["mode"] = "auth_required"
        r_au = admin.post(f"/api/v2/chats/{cid}/messages", {"to": ["neon"], "body": "Trigger auth"})
        au_jid = r_au["delivery"]["enqueued"][0]["job_id"]
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if admin.get(f"/api/v2/jobs/{au_jid}")["job"]["state"] == "failed":
                break
            time.sleep(0.05)
        w_info = next(x for x in admin.get("/api/v2/workers")["workers"] if x["worker_id"] == "neon@mac")
        assert w_info["auth_required"] is True
    finally:
        runner.stop.set()
        t.join(timeout=5.0)
