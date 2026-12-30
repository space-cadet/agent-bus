"""Tests for zero-dep stateless MCP server (14 tools) and Phase 2 agent-hub CLI commands."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from agent_hub.clients.cli import main as cli_main
from agent_hub.clients.http import HubClient, atomic_write_json
from agent_hub.clients.mcp import TOOLS_SPEC, McpServer


def _call_mcp(srv: McpServer, req_id: int, tool: str, args: dict | None = None) -> tuple[bool, dict]:
    resp = srv.handle_request(
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": tool, "arguments": args or {}},
        }
    )
    assert resp is not None
    res = resp["result"]
    return bool(res["isError"]), json.loads(res["content"][0]["text"])


def test_mcp_zero_third_party_deps_and_ignores_bridge_config(tmp_path: Path) -> None:
    env = dict(os.environ)
    env["AGENT_BUS_BRIDGE_CONFIG"] = str(tmp_path / "does-not-exist.json")
    env["AGENT_HUB_URL"] = "http://127.0.0.1:9"
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
    py_exe = "/Users/deepak/miniconda3/bin/python3"
    if not Path(py_exe).is_file():
        py_exe = sys.executable

    reqs = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
        ]
    ) + "\n"
    proc = subprocess.run(
        [py_exe, "-m", "agent_hub.clients.mcp"],
        input=reqs,
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [json.loads(line) for line in proc.stdout.strip().splitlines()]
    assert lines[0]["result"]["serverInfo"]["name"] == "agent-hub"
    assert len(lines[1]["result"]["tools"]) == 14


def test_mcp_all_14_tools_hints_and_least_privilege(live_hub) -> None:
    base = live_hub["base_url"]
    admin_client = HubClient(base, live_hub["admin_token"])
    neon_srv = McpServer(HubClient(base, live_hub["agent_tokens"]["neon"]), agent_name="neon")
    claude_srv = McpServer(HubClient(base, live_hub["agent_tokens"]["claude"]), agent_name="claude")

    assert len(TOOLS_SPEC) == 14
    err, help_data = _call_mcp(neon_srv, 1, "get_help")
    assert not err and help_data["stateless"] is True

    admin_client.post("/api/v2/projects", {"slug": "room", "kind": "discussion", "title": "Room", "default_team": ["neon", "codex"]})
    chat = admin_client.post("/api/v2/chats", {"project_id": "room", "title": "Design"})["chat"]
    cid = chat["chat_id"]

    # Directory, projects, chats, get_chat
    err, d = _call_mcp(neon_srv, 2, "list_agents")
    assert not err and any(a["id"] == "neon" for a in d["agents"])
    err, p = _call_mcp(neon_srv, 3, "list_projects")
    assert not err and [x["project_id"] for x in p["projects"]] == ["room"]
    err, ch = _call_mcp(neon_srv, 4, "list_chats", {"project_id": "room"})
    assert not err and ch["chats"][0]["chat_id"] == cid
    err, gc = _call_mcp(neon_srv, 5, "get_chat", {"chat_id": cid})
    assert not err and gc["chat"]["chat_id"] == cid

    # Alias recipient rejected with 400 and full room-scoped hint payload preserved!
    err, bad = _call_mcp(neon_srv, 6, "post_message", {"chat_id": cid, "to": "gemini", "body": "oops"})
    assert err is True
    assert bad["error"]["code"] == "invalid_recipients"
    assert bad["error"]["suggestions"] == {"gemini": "neon"}
    assert "allowed_recipients" in bad["error"]

    # Valid message -> read, search, inbox, overview, job inspect & cancel
    err, posted = _call_mcp(neon_srv, 7, "post_message", {"chat_id": cid, "to": "codex", "body": "UniqueKeyword42 please review"})
    assert not err
    jid = posted["delivery"]["enqueued"][0]["job_id"]

    err, read = _call_mcp(neon_srv, 8, "read_chat", {"chat_id": cid})
    assert not err and len(read["messages"]) == 1
    err, srch = _call_mcp(neon_srv, 9, "search_messages", {"q": "UniqueKeyword42"})
    assert not err and len(srch["results"]) == 1
    err, ov = _call_mcp(neon_srv, 10, "get_overview")
    assert not err and ov["project_count"] == 1
    err, inb = _call_mcp(neon_srv, 11, "check_inbox")
    assert not err and "unread_chats" in inb

    # Non-member claude cannot read or search room
    err, c_read = _call_mcp(claude_srv, 12, "read_chat", {"chat_id": cid})
    assert err is True
    err, c_srch = _call_mcp(claude_srv, 13, "search_messages", {"q": "UniqueKeyword42"})
    assert not err and c_srch["results"] == []

    # Owner MCP can inspect/cancel job and claim/release locks
    owner_srv = McpServer(admin_client, agent_name="deepak")
    err, gj = _call_mcp(owner_srv, 14, "get_job", {"job_id": jid})
    assert not err and gj["job"]["state"] == "queued"
    err, cj = _call_mcp(owner_srv, 15, "cancel_job", {"job_id": jid, "reason": "done"})
    assert not err and cj["job"]["state"] == "cancelled"

    err, lk = _call_mcp(neon_srv, 16, "claim_lock", {"project_id": "room", "resource": "src/app.py", "reason": "edit"})
    assert not err and lk["lock"]["resource"] == "src/app.py"
    err, ul = _call_mcp(neon_srv, 17, "release_lock", {"project_id": "room", "resource": "src/app.py"})
    assert not err and ul["ok"] is True


def test_cli_setup_host_worker_doctor_and_restart(live_hub, tmp_path: Path, capsys) -> None:
    base_dir = tmp_path / "agent-hub"
    plist_dir = tmp_path / "plists"
    repo_root = tmp_path / "code"
    repo_root.mkdir()
    (repo_root / "app").mkdir()
    (repo_root / "app" / ".git").mkdir()

    atomic_write_json(base_dir / "admin-auth.json", {"token": live_hub["admin_token"]}, mode=0o600)

    rc = cli_main(
        [
            "setup-host",
            "--base-dir",
            str(base_dir),
            "--host-id",
            "mac-cli",
            "--server-url",
            live_hub["base_url"],
            "--root",
            str(repo_root),
            "--plist-dir",
            str(plist_dir),
            "--no-load",
        ]
    )
    assert rc == 0
    sh_out = json.loads(capsys.readouterr().out)
    assert sh_out["enrolled"] is True
    assert (plist_dir / "dev.agenthub.host.plist").is_file()

    rc = cli_main(
        [
            "setup-worker",
            "--base-dir",
            str(base_dir),
            "--agent",
            "neon",
            "--host-id",
            "mac-cli",
            "--server-url",
            live_hub["base_url"],
            "--plist-dir",
            str(plist_dir),
            "--no-load",
        ]
    )
    assert rc == 0
    sw_out = json.loads(capsys.readouterr().out)
    assert sw_out["enrolled"] is True
    assert sw_out["driver"] == "agy"
    assert (plist_dir / "dev.agenthub.neon.plist").is_file()

    # Doctor detects legacy AGENT_BUS_BRIDGE_CONFIG in MCP config
    bad_mcp = tmp_path / "bad_mcp.json"
    bad_mcp.write_text(json.dumps({"mcpServers": {"agent-bus": {"env": {"AGENT_BUS_BRIDGE_CONFIG": "/x"}}}}), encoding="utf-8")
    rc_bad = cli_main(
        ["doctor", "--base-dir", str(base_dir), "--server-url", live_hub["base_url"], "--plist-dir", str(plist_dir), "--mcp-config", str(bad_mcp), "--json"]
    )
    assert rc_bad == 1
    doc_bad = json.loads(capsys.readouterr().out)
    assert doc_bad["mcp_hygiene"]["ok"] is False

    # Doctor passes with clean MCP config
    clean_mcp = tmp_path / "clean_mcp.json"
    clean_mcp.write_text(json.dumps({"mcpServers": {"agent-hub": {"env": {"AGENT_NAME": "neon"}}}}), encoding="utf-8")
    rc_ok = cli_main(
        ["doctor", "--base-dir", str(base_dir), "--server-url", live_hub["base_url"], "--plist-dir", str(plist_dir), "--mcp-config", str(clean_mcp), "--json"]
    )
    assert rc_ok == 0
    doc_ok = json.loads(capsys.readouterr().out)
    assert doc_ok["ok"] is True
    assert doc_ok["server"]["healthz_ok"] is True
    assert doc_ok["server"]["auth_ok"] is True
    assert doc_ok["workspaces"]["available"] == 1

    # Restart dry-run emits launchctl commands without invoking launchctl
    rc_rst = cli_main(["restart", "all", "--plist-dir", str(plist_dir), "--dry-run"])
    assert rc_rst == 0
    rst_out = json.loads(capsys.readouterr().out)
    assert len(rst_out["results"]) == 2
    assert all(r["dry_run"] is True for r in rst_out["results"])
