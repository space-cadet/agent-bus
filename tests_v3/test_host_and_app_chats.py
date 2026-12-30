"""Tests for host workspace scanner, agy_sync, app_chats, and HostDaemon long-poll commands."""

from __future__ import annotations

import json
import stat
import threading
import time
from pathlib import Path

from agent_hub.clients.http import HubClient
from agent_hub.host import agy_sync, app_chats, daemon
from agent_hub.host.scanner import build_vps_workspaces_payload, scan_projects


def test_scanner_indicators_symlinks_unmounted_and_slug_reservation(tmp_path: Path) -> None:
    root_a = tmp_path / "root_a"
    root_b = tmp_path / "root_b"
    ext = tmp_path / "ext_root"
    root_a.mkdir()
    root_b.mkdir()
    ext.mkdir()

    orig = root_b / "demo"
    orig.mkdir()
    (orig / ".git").mkdir()

    # Symlink should be ignored
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    (root_a / "linked").symlink_to(outside)

    cfg = {
        "host_id": "mac",
        "label": "Mac",
        "max_mode": "read_write",
        "scan_roots": [str(root_a), str(root_b), str(ext)],
    }
    reg1 = scan_projects(cfg, now=100.0)
    assert "demo" in reg1["projects"]
    assert "linked" not in reg1["projects"]
    assert reg1["projects"]["demo"]["indicators"]["has_git"] is True

    # New folder in earlier scan root with same name must NOT hijack existing 'demo' slug
    new_demo = root_a / "demo"
    new_demo.mkdir()
    (new_demo / "package.json").write_text("{}", encoding="utf-8")
    reg2 = scan_projects(cfg, prior_registry=reg1, now=200.0)
    assert reg2["projects"]["demo"]["path"] == str(orig.resolve())
    other_slug = [k for k, v in reg2["projects"].items() if v["path"] == str(new_demo.resolve())][0]
    assert other_slug != "demo"

    # Unmounted root preserves prior entries marked available=False
    cfg_unmounted = dict(cfg, scan_roots=[str(root_a), str(tmp_path / "missing_root")])
    reg3 = scan_projects(cfg_unmounted, prior_registry=reg2, now=300.0)
    assert reg3["projects"]["demo"]["available"] is False

    # VPS payload strips raw paths and converts indicators to list
    vps = build_vps_workspaces_payload(reg2)
    serialized = json.dumps(vps)
    assert str(tmp_path) not in serialized
    demo_vps = next(w for w in vps["workspaces"] if w["slug"] == "demo")
    assert "has_git" in demo_vps["indicators"]


def test_agy_sync_and_app_chats_safety(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("ANTIGRAVITY_LS_ADDRESS", raising=False)
    monkeypatch.delenv("ANTIGRAVITY_CSRF_TOKEN", raising=False)
    assert agy_sync.sync_agy_desktop(tmp_path) is False

    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "http://127.0.0.1:41234/")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "csrf-secret")
    assert agy_sync.sync_agy_desktop(tmp_path) is True
    out_file = tmp_path / "agy-desktop.json"
    assert stat.S_IMODE(out_file.stat().st_mode) == 0o600
    assert json.loads(out_file.read_text(encoding="utf-8"))["ls_address"] == "127.0.0.1:41234"

    # Path traversal blocked in _read_agy_transcript
    brain = tmp_path / "brain"
    conv_dir = brain / "abc-123" / ".system_generated" / "logs"
    conv_dir.mkdir(parents=True)
    transcript = conv_dir / "transcript.jsonl"
    transcript.write_text(
        "\n".join(
            [
                json.dumps({"type": "USER_INPUT", "content": "<USER_REQUEST>Hello</USER_REQUEST>"}),
                json.dumps({"type": "PLANNER_RESPONSE", "content": "Hi there"}),
            ]
        ),
        encoding="utf-8",
    )
    assert app_chats._read_agy_transcript(brain, "../abc-123") == []
    msgs = app_chats._read_agy_transcript(brain, "abc-123")
    assert msgs == [{"role": "user", "text": "Hello"}, {"role": "assistant", "text": "Hi there"}]

    assert app_chats.clamp_mode("read_write", "read_only") == "read_only"
    assert app_chats.clamp_mode("read_write", "read_write") == "read_write"

    parsed = app_chats._parse_agy_conversations_list(
        "12345678-1234-1234-1234-1234567890ab  1.2KB  2  2026-12-30 10:00  IDLE  Test Chat"
    )
    assert len(parsed) == 1 and parsed[0]["title"] == "Test Chat"


def test_host_daemon_e2e_workspace_app_chats_and_long_poll(live_hub, tmp_path: Path) -> None:
    base = live_hub["base_url"]
    admin = HubClient(base, live_hub["admin_token"])
    hdir = tmp_path / "host"
    hdir.mkdir()
    root = tmp_path / "repos"
    proj = root / "alpha"
    proj.mkdir(parents=True)
    (proj / ".git").mkdir()

    cfg_path = hdir / "host.json"
    cfg = daemon.init_host_config(
        cfg_path,
        host_id="mac-e2e",
        label="Mac E2E",
        server_url=base,
        roots=[str(root)],
        max_mode="read_only",
        base_dir=hdir,
    )
    tok = daemon.ensure_host_credential(cfg, admin_token=live_hub["admin_token"], base_dir=hdir)
    hc = HubClient(base, tok)

    sync_res = daemon.sync_workspaces_once(cfg_path, push=True, client=hc, base_dir=hdir)
    assert sync_res["available"] == 1 and sync_res["pushed"] is True
    hosts = admin.get("/api/v2/hosts")["hosts"]
    assert hosts[0]["workspaces"][0]["slug"] == "alpha"
    assert str(tmp_path) not in json.dumps(hosts)

    seen_modes: list[str] = []

    def _fake_exec(_bdir, _app, action, payload, *, max_mode="read_only"):
        seen_modes.append(max_mode)
        return {"ok": True, "action": action, "echo": payload}

    hd = daemon.HostDaemon(
        cfg_path,
        client=hc,
        base_dir=hdir,
        collector=lambda _b: {
            "apps": {"codex": [{"app": "codex", "id": "t-1", "title": "Thread One"}]},
            "status": {"codex": {"available": True, "error": "", "count": 1}},
        },
        executor=_fake_exec,
        poll_timeout_sec=5.0,
    )
    daemon.sync_app_chats_once(cfg, base_dir=hdir, push=True, client=hc, collector=hd._collector)
    app_data = admin.get("/api/v2/host/app-chats")["hosts"][0]["data"]
    assert app_data["apps"]["codex"][0]["id"] == "t-1"
    assert app_data["status"]["codex"]["available"] is True

    # Start long-poll before owner queues command to verify instant event wakeup
    polled_done: list[dict] = []
    t = threading.Thread(target=lambda: polled_done.append(hd.poll_command_once() or {}), daemon=True)
    t.start()
    time.sleep(0.15)
    cmd = admin.post(
        "/api/v2/host/commands",
        {"host_id": "mac-e2e", "app": "codex", "action": "send", "payload": {"id": "t-1", "prompt": "hi"}},
    )["command"]
    t.join(timeout=4.0)
    assert seen_modes == ["read_only"]
    done = admin.get(f"/api/v2/host/commands/{cmd['command_id']}")["command"]
    assert done["state"] == "succeeded"
    assert done["result"]["echo"]["prompt"] == "hi"
