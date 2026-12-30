"""Unified `agent-hub` CLI for server, host, workers, dotmail, MCP, and diagnostics."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import sys
import urllib.parse
from pathlib import Path
from typing import Any

from agent_hub.clients.http import (
    HubClient,
    HubHttpError,
    atomic_write_json,
    default_base_dir,
    resolve_token,
)
from agent_hub.clients.launchd import (
    DEFAULT_LAUNCH_AGENTS_DIR,
    launchd_service_status,
    plist_label_for,
    plist_path_for,
    render_launchd_plist,
    restart_launchd_service,
    write_launchd_plist,
)


def _safe_name(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]+", "_", value.strip())


def _default_driver_command(driver: str) -> list[str]:
    home = Path.home()
    if driver == "agy":
        agy_bin = str(home / ".local" / "bin" / "agy")
        return [
            agy_bin if Path(agy_bin).is_file() else (shutil.which("agy") or agy_bin),
            "--no-server",
            "--sandbox",
            "--mode",
            "plan",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--effort",
            "medium",
        ]
    if driver == "codex":
        bundled = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"
        codex_bin = bundled if Path(bundled).is_file() else (shutil.which("codex") or "codex")
        return [codex_bin, "exec", "--sandbox", "read-only"]
    if driver == "claude":
        cl_bin = str(home / ".local" / "bin" / "claude")
        return [
            cl_bin if Path(cl_bin).is_file() else (shutil.which("claude") or cl_bin),
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
        ]
    raise ValueError(f"Unsupported driver: {driver}")


# -------------------- Phase 1 server commands (lazy imports) --------------------


def _cmd_init(args: argparse.Namespace) -> int:
    from agent_hub.server.auth import AuthService
    from agent_hub.server.config import ServerConfig, load_or_create_server_bootstrap
    from agent_hub.server.store import HubStore

    cfg = ServerConfig.from_env(base_dir=args.base_dir, public_url=args.public_url)
    load_or_create_server_bootstrap(cfg, public_url=args.public_url)
    store = HubStore(cfg.db_path)
    bootstrap = load_or_create_server_bootstrap(cfg)
    auth = AuthService(store, session_secret=str(bootstrap["session_secret"]))
    raw_token = auth.ensure_admin_token()
    out: dict[str, Any] = {
        "ok": True,
        "base_dir": str(cfg.base_dir),
        "db_path": str(cfg.db_path),
        "migrations": store.applied_migrations(),
        "admin_token_created": raw_token is not None,
    }
    if raw_token is not None:
        out["admin_token"] = raw_token
    print(json.dumps(out, indent=2))
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from agent_hub.server.api import create_app
    from agent_hub.server.config import ServerConfig

    cfg = ServerConfig.from_env(base_dir=args.base_dir, public_url=args.public_url)
    app = create_app(cfg)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def _cmd_migrate(args: argparse.Namespace) -> int:
    from agent_hub.server.migrate_v2 import migrate_v2

    summary = migrate_v2(
        Path(args.source),
        Path(args.target),
        dry_run=bool(args.dry_run),
    )
    print(json.dumps(summary, indent=2))
    return 0


def _cmd_backup(args: argparse.Namespace) -> int:
    from agent_hub.server.config import ServerConfig
    from agent_hub.server.store import HubStore

    cfg = ServerConfig.from_env(base_dir=args.base_dir)
    store = HubStore(cfg.db_path)
    dest = store.backup(Path(args.out))
    print(json.dumps({"ok": True, "backup_path": str(dest)}, indent=2))
    return 0


def _cmd_export_md(args: argparse.Namespace) -> int:
    from agent_hub.server.config import ServerConfig
    from agent_hub.server.store import HubStore

    cfg = ServerConfig.from_env(base_dir=args.base_dir)
    store = HubStore(cfg.db_path)
    md = store.export_chat_markdown(args.chat)
    if args.out:
        out_path = Path(args.out).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(md, encoding="utf-8")
        print(json.dumps({"ok": True, "out": str(out_path)}, indent=2))
    else:
        sys.stdout.write(md)
    return 0


# -------------------- Phase 2 client / host / worker / dotmail commands --------------------


def _cmd_mcp(_args: argparse.Namespace) -> int:
    from agent_hub.clients.mcp import run_stdio

    return run_stdio()


def _cmd_host(args: argparse.Namespace) -> int:
    from agent_hub.host import agy_sync, daemon

    bdir = default_base_dir(args.base_dir)
    cfg_path = Path(args.config).expanduser() if args.config else daemon.default_host_config_path(bdir)
    action = args.host_cmd
    if action == "init":
        cfg = daemon.init_host_config(
            cfg_path,
            host_id=args.host_id,
            label=args.label,
            server_url=args.server_url,
            roots=args.root,
            max_mode=args.max_mode,
            base_dir=bdir,
        )
        print(json.dumps({"ok": True, "config": str(cfg_path), "host_id": cfg["host_id"], "max_mode": cfg["max_mode"]}, indent=2))
        return 0
    if action == "scan":
        print(json.dumps(daemon.sync_workspaces_once(cfg_path, push=not args.no_push, base_dir=bdir), indent=2))
        return 0
    if action == "add-root":
        print(json.dumps(daemon.add_root(cfg_path, args.path, depth=args.depth, push=not args.no_push), indent=2))
        return 0
    if action == "remove-root":
        print(json.dumps(daemon.remove_root(cfg_path, args.path, push=not args.no_push), indent=2))
        return 0
    if action == "add-project":
        print(json.dumps(daemon.add_project(cfg_path, args.path, slug=args.slug, name=args.name, push=not args.no_push), indent=2))
        return 0
    if action == "remove-project":
        print(json.dumps(daemon.remove_project(cfg_path, args.target, push=not args.no_push), indent=2))
        return 0
    if action == "forget-project":
        print(json.dumps(daemon.forget_project(cfg_path, args.slug, push=not args.no_push), indent=2))
        return 0
    if action == "set-ceiling":
        print(json.dumps(daemon.set_ceiling(cfg_path, args.mode, push=not args.no_push), indent=2))
        return 0
    if action == "sync-agy-desktop":
        print(json.dumps({"synced": agy_sync.sync_agy_desktop(bdir)}, indent=2))
        return 0
    if action == "sync-app-chats":
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        print(json.dumps(daemon.sync_app_chats_once(cfg, base_dir=bdir, push=not args.no_push), indent=2))
        return 0
    if action == "serve":
        daemon.HostDaemon(cfg_path, base_dir=bdir).run(push=not args.no_push)
        return 0
    raise ValueError(f"Unknown host command: {action}")


def _cmd_worker_run(args: argparse.Namespace) -> int:
    from agent_hub.worker.runner import WorkerRunner

    cfg = json.loads(Path(args.config).expanduser().read_text(encoding="utf-8"))
    runner = WorkerRunner(cfg)
    try:
        runner.run(once=bool(args.once))
    except KeyboardInterrupt:
        pass
    return 0


def _cmd_dotmail_notify(args: argparse.Namespace) -> int:
    from agent_hub.drivers.dotmail import DotmailNotifier

    cfg = json.loads(Path(args.config).expanduser().read_text(encoding="utf-8"))
    DotmailNotifier(cfg, Path(args.state)).run(once=bool(args.once))
    return 0


def _cmd_dotmail_client(args: argparse.Namespace) -> int:
    from agent_hub.drivers.dotmail import DotmailClient

    creds_path = Path(args.credentials).expanduser()
    cfg = json.loads(creds_path.read_text(encoding="utf-8"))
    state_path = creds_path.with_name("pending.json")
    client = DotmailClient(cfg, state_path)
    action = args.client_action
    if action == "verify":
        out = client.agent_client.get("/api/v2/auth/me")
    elif action == "status":
        out = client.status()
    elif action == "claim":
        out = client.get_request()
    elif action == "reply":
        out = client.reply(args.body)
    else:
        raise ValueError(f"Unknown dotmail client action: {action}")
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def _cmd_setup_host(args: argparse.Namespace) -> int:
    from agent_hub.host import daemon

    bdir = default_base_dir(args.base_dir)
    cfg_path = daemon.default_host_config_path(bdir)
    plist_dir = Path(args.plist_dir).expanduser() if args.plist_dir else DEFAULT_LAUNCH_AGENTS_DIR
    plist_path = plist_path_for("host", plist_dir)
    label = plist_label_for("host")
    log_path = bdir / "logs" / "host.log"
    enrolled = False

    cfg = daemon.init_host_config(
        cfg_path,
        host_id=args.host_id,
        label=args.label,
        server_url=args.server_url,
        roots=args.root,
        max_mode=args.max_mode,
        base_dir=bdir,
    ) if not args.dry_run else daemon.load_or_default_host_config(cfg_path, base_dir=bdir)
    if args.dry_run:
        if args.host_id:
            cfg["host_id"] = args.host_id
        if args.label:
            cfg["label"] = args.label
        if args.server_url:
            cfg["server_url"] = args.server_url.rstrip("/")
        if args.max_mode:
            cfg["max_mode"] = args.max_mode

    if not args.dry_run and not args.no_enroll:
        state_path = Path(cfg.get("state_file") or (bdir / "credentials" / f"host-{cfg['host_id']}.json"))
        if not state_path.is_file():
            daemon.ensure_host_credential(cfg, base_dir=bdir)
            enrolled = True

    scan_res = None
    if not args.dry_run:
        scan_res = daemon.sync_workspaces_once(cfg_path, push=not (args.no_enroll or args.no_push), base_dir=bdir)

    plist_bytes = render_launchd_plist(
        label,
        [sys.executable, "-u", "-m", "agent_hub.clients.cli", "host", "--base-dir", str(bdir), "serve"],
        env={"AGENT_HUB_BASE_DIR": str(bdir), "AGENT_HUB_URL": str(cfg.get("server_url") or "")},
        log_path=log_path,
    )
    restart_res = None
    if not args.dry_run:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        write_launchd_plist(plist_path, plist_bytes)
        if not args.no_load:
            restart_res = restart_launchd_service(label, plist_path)

    print(
        json.dumps(
            {
                "ok": True,
                "dry_run": bool(args.dry_run),
                "config": str(cfg_path),
                "host_id": cfg["host_id"],
                "enrolled": enrolled,
                "scan": scan_res,
                "plist": str(plist_path),
                "label": label,
                "loaded": bool(restart_res and restart_res.get("ok")),
                "restart": restart_res,
            },
            indent=2,
        )
    )
    return 0


def _cmd_setup_worker(args: argparse.Namespace) -> int:
    bdir = default_base_dir(args.base_dir)
    agent_id = args.agent.strip().lower()
    host_id = args.host_id or "mac1"
    worker_id = args.worker_id or f"{agent_id}@{host_id}"
    driver = args.driver or ("agy" if agent_id == "neon" else agent_id)
    server_url = (args.server_url or os.environ.get("AGENT_HUB_URL") or "https://quantumofgravity.com/agent-hub-api").rstrip("/")
    command = list(args.command) if args.command else _default_driver_command(driver)
    projects = [p.strip() for p in (args.projects or "*").split(",") if p.strip()] or ["*"]

    worker_cfg_path = bdir / "workers" / f"{agent_id}.json"
    safe_wid = _safe_name(worker_id)
    tok_path = Path(args.token_file).expanduser() if args.token_file else (bdir / "credentials" / f"worker-{safe_wid}.json")
    enrolled = False

    if not args.dry_run and not args.no_enroll and not tok_path.is_file():
        adm = resolve_token(base_dir=bdir, admin=True)
        client = HubClient(server_url, adm, user_agent="agent-hub-setup/3.0", timeout=20.0)
        res = client.post(
            "/api/v2/workers",
            {
                "worker_id": worker_id,
                "agent_id": agent_id,
                "host_id": host_id,
                "location": args.location,
                "projects": projects,
                "capabilities": {"driver": driver, "wake_mode": "cli"},
            },
        )
        atomic_write_json(
            tok_path,
            {"worker_id": worker_id, "credential_id": res.get("credential_id", ""), "token": res["token"]},
            mode=0o600,
        )
        enrolled = True

    worker_cfg = {
        "worker_id": worker_id,
        "agent_id": agent_id,
        "host_id": host_id,
        "server_url": server_url,
        "base_dir": str(bdir),
        "driver": driver,
        "command": command,
        "worker_token_file": str(tok_path),
        "workspaces_file": str(bdir / "workspaces.json"),
        "projects": projects,
        "structured_replies": bool(args.structured_replies),
        "telemetry": not bool(args.no_telemetry),
        "capabilities": {"driver": driver, "wake_mode": "cli"},
    }
    plist_dir = Path(args.plist_dir).expanduser() if args.plist_dir else DEFAULT_LAUNCH_AGENTS_DIR
    plist_path = plist_path_for(agent_id, plist_dir)
    label = plist_label_for(agent_id)
    log_path = bdir / "logs" / f"worker-{agent_id}.log"

    plist_bytes = render_launchd_plist(
        label,
        [sys.executable, "-u", "-m", "agent_hub.clients.cli", "worker", "run", "--config", str(worker_cfg_path)],
        env={"AGENT_HUB_BASE_DIR": str(bdir), "AGENT_HUB_URL": server_url, "AGENT_NAME": agent_id},
        log_path=log_path,
    )
    restart_res = None
    if not args.dry_run:
        atomic_write_json(worker_cfg_path, worker_cfg, mode=0o600)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        write_launchd_plist(plist_path, plist_bytes)
        if not args.no_load:
            restart_res = restart_launchd_service(label, plist_path)

    print(
        json.dumps(
            {
                "ok": True,
                "dry_run": bool(args.dry_run),
                "worker_id": worker_id,
                "agent_id": agent_id,
                "driver": driver,
                "config": str(worker_cfg_path),
                "token_file": str(tok_path),
                "enrolled": enrolled,
                "plist": str(plist_path),
                "label": label,
                "loaded": bool(restart_res and restart_res.get("ok")),
                "restart": restart_res,
            },
            indent=2,
        )
    )
    return 0


def _check_mode_0600(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"path": str(path), "exists": False, "ok": True}
    mode = stat.S_IMODE(path.stat().st_mode)
    return {"path": str(path), "exists": True, "mode": oct(mode), "ok": (mode & 0o077) == 0}


def _cmd_doctor(args: argparse.Namespace) -> int:
    bdir = default_base_dir(args.base_dir)
    plist_dir = Path(args.plist_dir).expanduser() if args.plist_dir else DEFAULT_LAUNCH_AGENTS_DIR
    mcp_cfg_path = Path(args.mcp_config).expanduser() if args.mcp_config else (Path.home() / ".gemini" / "antigravity" / "mcp_config.json")
    server_url = (args.server_url or os.environ.get("AGENT_HUB_URL") or "").strip().rstrip("/")

    # 1. File permissions
    sensitive_files: list[Path] = [bdir / "server.json", bdir / "admin-auth.json", bdir / "host.json", bdir / "agy-desktop.json"]
    for sub in ("credentials", "workers"):
        sdir = bdir / sub
        if sdir.is_dir():
            sensitive_files.extend(sorted(p for p in sdir.glob("*.json") if p.is_file()))
    perm_checks = [_check_mode_0600(p) for p in sensitive_files if p.exists()]
    perms_ok = all(c["ok"] for c in perm_checks)

    # 2. Server health & auth
    server_check: dict[str, Any] = {"configured": bool(server_url), "healthz_ok": None, "auth_ok": None}
    if server_url:
        try:
            hc = HubClient(server_url, None, user_agent="agent-hub-doctor/3.0", timeout=10.0)
            res = hc.get("/healthz", authenticated=False)
            server_check["healthz_ok"] = bool(res.get("ok"))
        except Exception as exc:
            server_check["healthz_ok"] = False
            server_check["healthz_error"] = str(exc)[:180]
        try:
            tok = resolve_token(base_dir=bdir, admin=True)
            ac = HubClient(server_url, tok, user_agent="agent-hub-doctor/3.0", timeout=10.0)
            me = ac.get("/api/v2/auth/me")
            server_check["auth_ok"] = True
            server_check["principal"] = me.get("principal")
        except HubHttpError as exc:
            server_check["auth_ok"] = False
            server_check["auth_error"] = exc.message
        except Exception:
            server_check["auth_ok"] = None

    # 3. Driver binaries
    binaries: dict[str, dict[str, Any]] = {}
    for name in ("agy", "codex", "claude"):
        cmd = _default_driver_command(name)
        b = cmd[0]
        binaries[name] = {"path": b, "executable": bool(Path(b).is_file() and os.access(b, os.X_OK))}

    # 4. MCP config hygiene (no legacy AGENT_BUS_BRIDGE_CONFIG)
    mcp_hygiene: dict[str, Any] = {"path": str(mcp_cfg_path), "exists": mcp_cfg_path.is_file(), "ok": True, "issues": []}
    if mcp_cfg_path.is_file():
        try:
            raw_text = mcp_cfg_path.read_text(encoding="utf-8")
            json.loads(raw_text)
            if "AGENT_BUS_BRIDGE_CONFIG" in raw_text:
                mcp_hygiene["ok"] = False
                mcp_hygiene["issues"].append("AGENT_BUS_BRIDGE_CONFIG present in MCP config (causes singleton lock conflict)")
        except Exception as exc:
            mcp_hygiene["ok"] = False
            mcp_hygiene["issues"].append(f"Invalid JSON: {exc}")

    # 5. LaunchAgent plists/status
    services: list[dict[str, Any]] = []
    if plist_dir.is_dir():
        for pf in sorted(plist_dir.glob("dev.agenthub.*.plist")):
            label = pf.stem
            st = launchd_service_status(label)
            st["plist"] = str(pf)
            services.append(st)

    # 6. Workspaces availability
    ws_path = bdir / "workspaces.json"
    ws_check: dict[str, Any] = {"path": str(ws_path), "exists": ws_path.is_file(), "total": 0, "available": 0}
    if ws_path.is_file():
        try:
            data = json.loads(ws_path.read_text(encoding="utf-8"))
            projects = data.get("projects") if isinstance(data, dict) else {}
            if isinstance(projects, dict):
                ws_check["total"] = len(projects)
                ws_check["available"] = sum(1 for p in projects.values() if isinstance(p, dict) and p.get("available"))
        except Exception as exc:
            ws_check["error"] = str(exc)[:180]

    report = {
        "ok": perms_ok and mcp_hygiene["ok"] and (server_check["healthz_ok"] is not False),
        "base_dir": str(bdir),
        "permissions": {"ok": perms_ok, "files": perm_checks},
        "server": server_check,
        "drivers": binaries,
        "mcp_hygiene": mcp_hygiene,
        "launchd_services": services,
        "workspaces": ws_check,
    }
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"Agent Hub doctor: {'OK' if report['ok'] else 'ISSUES FOUND'}")
        print(f"  Base dir: {bdir} (perms ok={perms_ok})")
        print(f"  Server: {server_url or '(not set)'} healthz={server_check['healthz_ok']} auth={server_check['auth_ok']}")
        print(f"  MCP hygiene: ok={mcp_hygiene['ok']} ({mcp_cfg_path})")
        for name, info in binaries.items():
            print(f"  Driver {name}: {'ok' if info['executable'] else 'missing'} ({info['path']})")
        print(f"  Workspaces: {ws_check['available']}/{ws_check['total']} available")
        for svc in services:
            print(f"  LaunchAgent {svc['label']}: {svc['state']} (pid={svc['pid']})")
    return 0 if report["ok"] else 1


def _cmd_restart(args: argparse.Namespace) -> int:
    plist_dir = Path(args.plist_dir).expanduser() if args.plist_dir else DEFAULT_LAUNCH_AGENTS_DIR
    target = args.target.strip().lower()
    targets: list[tuple[str, Path]] = []
    if target == "all":
        if plist_dir.is_dir():
            for pf in sorted(plist_dir.glob("dev.agenthub.*.plist")):
                targets.append((pf.stem, pf))
    else:
        label = plist_label_for(target)
        pf = plist_path_for(target, plist_dir)
        targets.append((label, pf))

    results = []
    for label, pf in targets:
        if not pf.is_file() and not args.dry_run:
            results.append({"label": label, "plist": str(pf), "ok": False, "error": "Plist not found"})
            continue
        results.append(restart_launchd_service(label, pf, dry_run=bool(args.dry_run)))
    print(json.dumps({"target": target, "dry_run": bool(args.dry_run), "results": results}, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-hub",
        description="Agent Hub v3 control plane, host, worker, MCP, and maintenance CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # Phase 1 commands
    p_init = sub.add_parser("init", help="Initialize hub.sqlite and server.json")
    p_init.add_argument("--base-dir", default=None, help="Base dir (default: ~/.agent-hub)")
    p_init.add_argument("--public-url", default=None, help="Public hub URL")
    p_init.set_defaults(func=_cmd_init)

    p_serve = sub.add_parser("serve", help="Run the FastAPI /api/v2/ control plane")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8766)
    p_serve.add_argument("--base-dir", default=None, help="Base dir (default: ~/.agent-hub)")
    p_serve.add_argument("--public-url", default=None, help="Public hub URL")
    p_serve.set_defaults(func=_cmd_serve)

    p_mig = sub.add_parser("migrate", help="Losslessly migrate v2 (~/.agent-bus) into v3 hub.sqlite")
    p_mig.add_argument("--from", dest="source", required=True, help="Source v2 directory")
    p_mig.add_argument("--to", dest="target", required=True, help="Target v3 directory")
    p_mig.add_argument("--dry-run", action="store_true", help="Simulate against a temp copy without modifying target")
    p_mig.set_defaults(func=_cmd_migrate)

    p_bak = sub.add_parser("backup", help="Create a hot SQLite backup via VACUUM INTO")
    p_bak.add_argument("--base-dir", default=None, help="Base dir (default: ~/.agent-hub)")
    p_bak.add_argument("--out", required=True, help="Destination backup file path")
    p_bak.set_defaults(func=_cmd_backup)

    p_exp = sub.add_parser("export-md", help="Export a chat thread to Markdown")
    p_exp.add_argument("--base-dir", default=None, help="Base dir (default: ~/.agent-hub)")
    p_exp.add_argument("--chat", required=True, help="Chat ULID to export")
    p_exp.add_argument("--out", default=None, help="Optional output Markdown path")
    p_exp.set_defaults(func=_cmd_export_md)

    # Phase 2 commands
    p_mcp = sub.add_parser("mcp", help="Run strictly stateless zero-dep MCP stdio server")
    p_mcp.set_defaults(func=_cmd_mcp)

    p_host = sub.add_parser("host", help="Host workspace scanner, app-chats sync, and daemon")
    p_host.add_argument("--base-dir", default=None)
    p_host.add_argument("--config", default=None)
    host_sub = p_host.add_subparsers(dest="host_cmd", required=True)

    ph_init = host_sub.add_parser("init")
    ph_init.add_argument("--host-id", default=None)
    ph_init.add_argument("--label", default=None)
    ph_init.add_argument("--server-url", default=None)
    ph_init.add_argument("--root", action="append", default=None)
    ph_init.add_argument("--max-mode", default=None)
    ph_init.set_defaults(func=_cmd_host)

    ph_serve = host_sub.add_parser("serve")
    ph_serve.add_argument("--no-push", action="store_true")
    ph_serve.set_defaults(func=_cmd_host)

    ph_scan = host_sub.add_parser("scan")
    ph_scan.add_argument("--no-push", action="store_true")
    ph_scan.set_defaults(func=_cmd_host)

    ph_ar = host_sub.add_parser("add-root")
    ph_ar.add_argument("path")
    ph_ar.add_argument("--depth", type=int, default=1)
    ph_ar.add_argument("--no-push", action="store_true")
    ph_ar.set_defaults(func=_cmd_host)

    ph_rr = host_sub.add_parser("remove-root")
    ph_rr.add_argument("path")
    ph_rr.add_argument("--no-push", action="store_true")
    ph_rr.set_defaults(func=_cmd_host)

    ph_ap = host_sub.add_parser("add-project")
    ph_ap.add_argument("path")
    ph_ap.add_argument("--slug", default=None)
    ph_ap.add_argument("--name", default=None)
    ph_ap.add_argument("--no-push", action="store_true")
    ph_ap.set_defaults(func=_cmd_host)

    ph_rp = host_sub.add_parser("remove-project")
    ph_rp.add_argument("target")
    ph_rp.add_argument("--no-push", action="store_true")
    ph_rp.set_defaults(func=_cmd_host)

    ph_fp = host_sub.add_parser("forget-project")
    ph_fp.add_argument("slug")
    ph_fp.add_argument("--no-push", action="store_true")
    ph_fp.set_defaults(func=_cmd_host)

    ph_sc = host_sub.add_parser("set-ceiling")
    ph_sc.add_argument("mode")
    ph_sc.add_argument("--no-push", action="store_true")
    ph_sc.set_defaults(func=_cmd_host)

    ph_agy = host_sub.add_parser("sync-agy-desktop")
    ph_agy.set_defaults(func=_cmd_host)

    ph_apps = host_sub.add_parser("sync-app-chats")
    ph_apps.add_argument("--no-push", action="store_true")
    ph_apps.set_defaults(func=_cmd_host)

    p_worker = sub.add_parser("worker", help="Run isolated resilient agent workers")
    worker_sub = p_worker.add_subparsers(dest="worker_cmd", required=True)
    pw_run = worker_sub.add_parser("run")
    pw_run.add_argument("--config", required=True)
    pw_run.add_argument("--once", action="store_true")
    pw_run.set_defaults(func=_cmd_worker_run)

    p_dm = sub.add_parser("dotmail", help="Content-free Dotmail email-wake notifier and client")
    dm_sub = p_dm.add_subparsers(dest="dotmail_cmd", required=True)
    pdm_n = dm_sub.add_parser("notify")
    pdm_n.add_argument("--config", required=True)
    pdm_n.add_argument("--state", required=True)
    pdm_n.add_argument("--once", action="store_true")
    pdm_n.set_defaults(func=_cmd_dotmail_notify)
    pdm_c = dm_sub.add_parser("client")
    pdm_c.add_argument("--credentials", required=True)
    pdm_c.add_argument("client_action", choices=["verify", "status", "claim", "reply"])
    pdm_c.add_argument("--body", default="")
    pdm_c.set_defaults(func=_cmd_dotmail_client)

    p_sh = sub.add_parser("setup-host", help="Idempotently configure host.json, enroll, scan, and generate plist")
    p_sh.add_argument("--base-dir", default=None)
    p_sh.add_argument("--host-id", default="mac1")
    p_sh.add_argument("--label", default=None)
    p_sh.add_argument("--server-url", default=None)
    p_sh.add_argument("--root", action="append", default=None)
    p_sh.add_argument("--max-mode", default="read_only")
    p_sh.add_argument("--plist-dir", default=None)
    p_sh.add_argument("--no-enroll", action="store_true")
    p_sh.add_argument("--no-push", action="store_true")
    p_sh.add_argument("--no-load", action="store_true")
    p_sh.add_argument("--dry-run", action="store_true")
    p_sh.set_defaults(func=_cmd_setup_host)

    p_sw = sub.add_parser("setup-worker", help="Idempotently enroll worker, write config, and generate plist")
    p_sw.add_argument("--base-dir", default=None)
    p_sw.add_argument("--agent", required=True)
    p_sw.add_argument("--worker-id", default=None)
    p_sw.add_argument("--host-id", default="mac1")
    p_sw.add_argument("--driver", default=None)
    p_sw.add_argument("--location", default="local")
    p_sw.add_argument("--server-url", default=None)
    p_sw.add_argument("--projects", default="*")
    p_sw.add_argument("--command", action="append", default=None)
    p_sw.add_argument("--token-file", default=None)
    p_sw.add_argument("--structured-replies", action="store_true")
    p_sw.add_argument("--no-telemetry", action="store_true")
    p_sw.add_argument("--plist-dir", default=None)
    p_sw.add_argument("--no-enroll", action="store_true")
    p_sw.add_argument("--no-load", action="store_true")
    p_sw.add_argument("--dry-run", action="store_true")
    p_sw.set_defaults(func=_cmd_setup_worker)

    p_doc = sub.add_parser("doctor", help="Diagnose permissions, server health, drivers, MCP hygiene, and plists")
    p_doc.add_argument("--base-dir", default=None)
    p_doc.add_argument("--server-url", default=None)
    p_doc.add_argument("--plist-dir", default=None)
    p_doc.add_argument("--mcp-config", default=None)
    p_doc.add_argument("--json", action="store_true")
    p_doc.set_defaults(func=_cmd_doctor)

    p_rst = sub.add_parser("restart", help="Restart dev.agenthub.* LaunchAgent(s)")
    p_rst.add_argument("target", help="all, host, or canonical agent id")
    p_rst.add_argument("--plist-dir", default=None)
    p_rst.add_argument("--dry-run", action="store_true")
    p_rst.set_defaults(func=_cmd_restart)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
