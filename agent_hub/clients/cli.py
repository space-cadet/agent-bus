"""Unified `agent-hub` CLI (Phase 1: init, serve, migrate, backup, export-md)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agent_hub.server.auth import AuthService
from agent_hub.server.config import ServerConfig, load_or_create_server_bootstrap
from agent_hub.server.migrate_v2 import migrate_v2
from agent_hub.server.store import HubStore


def _cmd_init(args: argparse.Namespace) -> int:
    cfg = ServerConfig.from_env(base_dir=args.base_dir, public_url=args.public_url)
    load_or_create_server_bootstrap(cfg, public_url=args.public_url)
    store = HubStore(cfg.db_path)
    bootstrap = load_or_create_server_bootstrap(cfg)
    auth = AuthService(store, session_secret=str(bootstrap["session_secret"]))
    raw_token = auth.ensure_admin_token()
    out = {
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

    cfg = ServerConfig.from_env(base_dir=args.base_dir, public_url=args.public_url)
    app = create_app(cfg)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def _cmd_migrate(args: argparse.Namespace) -> int:
    summary = migrate_v2(
        Path(args.source),
        Path(args.target),
        dry_run=bool(args.dry_run),
    )
    print(json.dumps(summary, indent=2))
    return 0


def _cmd_backup(args: argparse.Namespace) -> int:
    cfg = ServerConfig.from_env(base_dir=args.base_dir)
    store = HubStore(cfg.db_path)
    dest = store.backup(Path(args.out))
    print(json.dumps({"ok": True, "backup_path": str(dest)}, indent=2))
    return 0


def _cmd_export_md(args: argparse.Namespace) -> int:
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-hub",
        description="Agent Hub v3 control plane and maintenance CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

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

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
