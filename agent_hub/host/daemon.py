"""Host daemon syncing workspace catalogs, native app chats, and owner commands on /api/v2/."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from agent_hub.clients.http import (
    HubClient,
    atomic_write_json,
    default_base_dir,
    read_token_file,
    resolve_token,
)
from agent_hub.host import app_chats as app_chats_mod
from agent_hub.host.scanner import (
    ALLOWED_HOST_MODES,
    DEFAULT_SCAN_ROOTS,
    build_vps_workspaces_payload,
    load_existing_registry,
    normalize_pinned_project,
    normalize_scan_root,
    scan_projects,
    slugify,
)

HOST_USER_AGENT = "agent-hub-host/3.0"
DEFAULT_SCAN_INTERVAL = 60


def default_host_config_path(base_dir: Path | str | None = None) -> Path:
    return default_base_dir(base_dir) / "host.json"


def default_host_config(base_dir: Path | str | None = None, *, host_id: str = "mac1") -> dict[str, Any]:
    bdir = default_base_dir(base_dir)
    return {
        "host_id": host_id,
        "label": host_id,
        "server_url": os.environ.get("AGENT_HUB_URL", "https://quantumofgravity.com/agent-hub-api").rstrip("/"),
        "scan_roots": list(DEFAULT_SCAN_ROOTS),
        "pinned_projects": [],
        "max_mode": "read_only",
        "scan_interval_sec": DEFAULT_SCAN_INTERVAL,
        "app_chats_interval_sec": 60,
        "workspaces_file": str(bdir / "workspaces.json"),
        "state_file": str(bdir / "credentials" / f"host-{host_id}.json"),
    }


def load_or_default_host_config(config_path: Path, *, base_dir: Path | str | None = None) -> dict[str, Any]:
    if config_path.is_file():
        return json.loads(config_path.read_text(encoding="utf-8"))
    return default_host_config(base_dir=base_dir or config_path.parent)


def init_host_config(
    config_path: Path,
    *,
    host_id: str | None = None,
    label: str | None = None,
    server_url: str | None = None,
    roots: list[str] | None = None,
    max_mode: str | None = None,
    base_dir: Path | str | None = None,
) -> dict[str, Any]:
    bdir = default_base_dir(base_dir or config_path.parent)
    cfg = load_or_default_host_config(config_path, base_dir=bdir)
    if host_id:
        cfg["host_id"] = host_id
        cfg["state_file"] = str(bdir / "credentials" / f"host-{host_id}.json")
    if label:
        cfg["label"] = label
    if server_url:
        cfg["server_url"] = server_url.rstrip("/")
    if roots:
        cfg["scan_roots"] = [str(Path(r).expanduser()) for r in roots]
    if max_mode:
        if max_mode not in ALLOWED_HOST_MODES:
            raise ValueError(f"Unsupported max_mode: {max_mode}")
        cfg["max_mode"] = max_mode
    atomic_write_json(config_path, cfg, mode=0o600)
    return cfg


def ensure_host_credential(
    cfg: dict[str, Any],
    *,
    admin_token: str | None = None,
    base_dir: Path | str | None = None,
) -> str:
    bdir = default_base_dir(base_dir)
    state_path = Path(
        cfg.get("state_file") or (bdir / "credentials" / f"host-{cfg.get('host_id', 'mac1')}.json")
    ).expanduser()
    if state_path.is_file():
        return read_token_file(state_path)
    server_url = str(cfg.get("server_url") or os.environ.get("AGENT_HUB_URL") or "").rstrip("/")
    if not server_url:
        raise RuntimeError("Missing server_url in host.json (or AGENT_HUB_URL)")
    adm = resolve_token(
        token=admin_token,
        token_file=cfg.get("admin_token_file"),
        base_dir=bdir,
        admin=True,
    )
    client = HubClient(server_url, adm, user_agent=HOST_USER_AGENT, timeout=20.0)
    payload = {
        "host_id": cfg.get("host_id", "mac1"),
        "label": cfg.get("label", cfg.get("host_id", "mac1")),
        "max_mode": cfg.get("max_mode", "read_only"),
    }
    res = client.post("/api/v2/hosts", payload)
    tok = str(res["token"])
    atomic_write_json(
        state_path,
        {
            "host_id": payload["host_id"],
            "credential_id": res.get("credential_id", ""),
            "token": tok,
            "enrolled_at": time.time(),
        },
        mode=0o600,
    )
    return tok


def _host_client(cfg: dict[str, Any], *, base_dir: Path | str | None = None, client: HubClient | None = None) -> HubClient:
    if client is not None:
        return client
    server_url = str(cfg.get("server_url") or os.environ.get("AGENT_HUB_URL") or "").rstrip("/")
    return HubClient(
        server_url,
        lambda: ensure_host_credential(cfg, base_dir=base_dir),
        user_agent=HOST_USER_AGENT,
        timeout=30.0,
    )


def sync_workspaces_once(
    config_path: Path,
    *,
    push: bool = True,
    client: HubClient | None = None,
    base_dir: Path | str | None = None,
) -> dict[str, Any]:
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    bdir = default_base_dir(base_dir or config_path.parent)
    workspaces_path = Path(cfg.get("workspaces_file") or (bdir / "workspaces.json")).expanduser()
    prior = load_existing_registry(workspaces_path)
    registry = scan_projects(cfg, prior_registry=prior)
    atomic_write_json(workspaces_path, registry, mode=0o600)
    pushed = False
    server_url = str(cfg.get("server_url") or os.environ.get("AGENT_HUB_URL") or "").rstrip("/")
    if push and (server_url or client is not None):
        hc = _host_client(cfg, base_dir=bdir, client=client)
        payload = build_vps_workspaces_payload(registry)
        enc_h = urllib.parse.quote(str(registry["host_id"]), safe="")
        hc.post(f"/api/v2/hosts/{enc_h}/workspaces", payload)
        pushed = True
    return {
        "host_id": registry["host_id"],
        "workspaces_file": str(workspaces_path),
        "total": len(registry["projects"]),
        "available": sum(1 for p in registry["projects"].values() if p["available"]),
        "pushed": pushed,
    }


def sync_app_chats_once(
    cfg: dict[str, Any],
    *,
    base_dir: Path | str | None = None,
    push: bool = True,
    client: HubClient | None = None,
    collector: Callable[[Path], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    bdir = default_base_dir(base_dir)
    collect_fn = collector or app_chats_mod.collect_all_app_chats
    payload = collect_fn(bdir)
    pushed = False
    server_url = str(cfg.get("server_url") or os.environ.get("AGENT_HUB_URL") or "").rstrip("/")
    if push and (server_url or client is not None):
        hc = _host_client(cfg, base_dir=bdir, client=client)
        enc_h = urllib.parse.quote(str(cfg["host_id"]), safe="")
        hc.post(f"/api/v2/hosts/{enc_h}/app-chats", payload)
        pushed = True
    total = sum(len(v) for v in (payload.get("apps") or {}).values() if isinstance(v, list))
    return {"total": total, "status": payload.get("status") or {}, "pushed": pushed}


def add_root(config_path: Path, path: str, *, depth: int = 1, push: bool = True) -> dict[str, Any]:
    cfg = load_or_default_host_config(config_path)
    target = str(Path(path).expanduser())
    roots = list(cfg.get("scan_roots") or [])
    entry: Any = {"path": target, "depth": depth} if depth > 1 else target
    existing = [normalize_scan_root(r)["path"] for r in roots]
    if target in existing:
        roots[existing.index(target)] = entry
    else:
        roots.append(entry)
    cfg["scan_roots"] = roots
    atomic_write_json(config_path, cfg, mode=0o600)
    return {"scan_roots": roots, "sync": sync_workspaces_once(config_path, push=push)}


def remove_root(config_path: Path, path: str, *, push: bool = True) -> dict[str, Any]:
    cfg = load_or_default_host_config(config_path)
    target = str(Path(path).expanduser())
    roots = [r for r in (cfg.get("scan_roots") or []) if normalize_scan_root(r)["path"] != target]
    cfg["scan_roots"] = roots
    atomic_write_json(config_path, cfg, mode=0o600)
    return {"scan_roots": roots, "sync": sync_workspaces_once(config_path, push=push)}


def add_project(config_path: Path, path: str, *, slug: str | None = None, name: str | None = None, push: bool = True) -> dict[str, Any]:
    cfg = load_or_default_host_config(config_path)
    p = Path(path).expanduser()
    pin = {"path": str(p), "name": name or p.name, "slug": slugify(slug or name or p.name)}
    pins = [x for x in (cfg.get("pinned_projects") or []) if normalize_pinned_project(x)["path"] != pin["path"]]
    pins.append(pin)
    cfg["pinned_projects"] = pins
    atomic_write_json(config_path, cfg, mode=0o600)
    return {"pinned": pin, "sync": sync_workspaces_once(config_path, push=push)}


def remove_project(config_path: Path, target: str, *, push: bool = True) -> dict[str, Any]:
    cfg = load_or_default_host_config(config_path)
    needle_path = str(Path(target).expanduser())
    needle_slug = slugify(target)
    pins = [
        x for x in (cfg.get("pinned_projects") or [])
        if normalize_pinned_project(x)["path"] != needle_path and normalize_pinned_project(x)["slug"] != needle_slug
    ]
    cfg["pinned_projects"] = pins
    atomic_write_json(config_path, cfg, mode=0o600)
    return {"pinned_projects": pins, "sync": sync_workspaces_once(config_path, push=push)}


def forget_project(config_path: Path, slug: str, *, push: bool = True) -> dict[str, Any]:
    cfg = load_or_default_host_config(config_path)
    bdir = default_base_dir(config_path.parent)
    workspaces_path = Path(cfg.get("workspaces_file") or (bdir / "workspaces.json")).expanduser()
    clean_slug = slugify(slug)
    prior = load_existing_registry(workspaces_path)
    projects = dict(prior.get("projects") or {})
    removed = projects.pop(clean_slug, None) is not None
    if removed:
        prior["projects"] = projects
        atomic_write_json(workspaces_path, prior, mode=0o600)
    return {"forgotten": clean_slug, "removed": removed, "sync": sync_workspaces_once(config_path, push=push)}


def set_ceiling(config_path: Path, mode: str, *, push: bool = True) -> dict[str, Any]:
    clean = str(mode).strip()
    if clean not in ALLOWED_HOST_MODES:
        raise ValueError(f"Unsupported max_mode: {clean} (choose from {', '.join(ALLOWED_HOST_MODES)})")
    cfg = load_or_default_host_config(config_path)
    cfg["max_mode"] = clean
    atomic_write_json(config_path, cfg, mode=0o600)
    return {"max_mode": clean, "sync": sync_workspaces_once(config_path, push=push)}


class HostDaemon:
    """Runs workspace scan sync, native app-chat sync, and long-poll command execution."""

    def __init__(
        self,
        config_path: Path,
        *,
        client: HubClient | None = None,
        base_dir: Path | str | None = None,
        collector: Callable[[Path], dict[str, Any]] | None = None,
        executor: Callable[..., dict[str, Any]] | None = None,
        poll_timeout_sec: float = 20.0,
    ) -> None:
        self.config_path = Path(config_path).expanduser()
        self.base_dir = default_base_dir(base_dir or self.config_path.parent)
        self._client = client
        self._collector = collector
        self._executor = executor or app_chats_mod.execute_app_chat_action
        self.poll_timeout_sec = float(poll_timeout_sec)
        self.stop = threading.Event()
        self._refresh_chats = threading.Event()

    def _load_cfg(self) -> dict[str, Any]:
        return json.loads(self.config_path.read_text(encoding="utf-8"))

    def poll_command_once(self) -> dict[str, Any] | None:
        cfg = self._load_cfg()
        host_id = str(cfg.get("host_id") or "")
        max_mode = str(cfg.get("max_mode") or "read_only")
        hc = _host_client(cfg, base_dir=self.base_dir, client=self._client)
        enc_h = urllib.parse.quote(host_id, safe="")
        res = hc.post(
            f"/api/v2/hosts/{enc_h}/commands/poll",
            {},
            params={"timeout_sec": self.poll_timeout_sec},
            timeout=self.poll_timeout_sec + 10.0,
        )
        cmd = res.get("command") if isinstance(res, dict) else None
        if not isinstance(cmd, dict):
            return None
        cid = int(cmd["command_id"])
        app = str(cmd.get("app") or "")
        action = str(cmd.get("action") or "")
        payload = cmd.get("payload") if isinstance(cmd.get("payload"), dict) else {}
        try:
            out = self._executor(self.base_dir, app, action, payload, max_mode=max_mode)
            if action == "refresh":
                hc.post(f"/api/v2/hosts/{enc_h}/app-chats", out, timeout=20.0)
            done = hc.post(
                f"/api/v2/hosts/{enc_h}/commands/{cid}/result",
                {"ok": True, "result": out},
                timeout=20.0,
            )
            if action in ("start", "send", "stop", "archive", "rename"):
                self._refresh_chats.set()
            return done.get("command") if isinstance(done, dict) else done
        except Exception as exc:
            with contextlib.suppress(Exception):
                hc.post(
                    f"/api/v2/hosts/{enc_h}/commands/{cid}/result",
                    {"ok": False, "error": str(exc)[:280]},
                    timeout=15.0,
                )
            return None

    def _app_chats_loop(self) -> None:
        while not self.stop.is_set():
            interval = 60
            try:
                cfg = self._load_cfg()
                interval = max(20, int(cfg.get("app_chats_interval_sec", 60)))
                res = sync_app_chats_once(
                    cfg,
                    base_dir=self.base_dir,
                    push=True,
                    client=self._client,
                    collector=self._collector,
                )
                print(
                    f"Host app-chats: {res['total']} chats synced (pushed={res['pushed']})",
                    file=sys.stderr,
                    flush=True,
                )
            except Exception as exc:
                print(f"Host app-chats sync error: {exc}", file=sys.stderr, flush=True)
            self._refresh_chats.wait(interval)
            self._refresh_chats.clear()

    def _command_loop(self) -> None:
        while not self.stop.is_set():
            try:
                self.poll_command_once()
            except Exception as exc:
                print(f"Host command loop error: {exc}", file=sys.stderr, flush=True)
                self.stop.wait(5.0)

    def run(self, *, push: bool = True) -> None:
        def _stop(_sig: Any, _frame: Any) -> None:
            self.stop.set()
            self._refresh_chats.set()

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

        chats_thread: threading.Thread | None = None
        cmd_thread: threading.Thread | None = None
        if push:
            chats_thread = threading.Thread(target=self._app_chats_loop, daemon=True)
            cmd_thread = threading.Thread(target=self._command_loop, daemon=True)
            chats_thread.start()
            cmd_thread.start()
        try:
            while not self.stop.is_set():
                interval = DEFAULT_SCAN_INTERVAL
                try:
                    cfg = self._load_cfg()
                    interval = max(10, int(cfg.get("scan_interval_sec", DEFAULT_SCAN_INTERVAL)))
                    res = sync_workspaces_once(
                        self.config_path,
                        push=push,
                        client=self._client,
                        base_dir=self.base_dir,
                    )
                    print(
                        f"Host {res['host_id']}: {res['available']}/{res['total']} workspaces available (pushed={res['pushed']})",
                        file=sys.stderr,
                        flush=True,
                    )
                except Exception as exc:
                    print(f"Host sync error: {exc}", file=sys.stderr, flush=True)
                self.stop.wait(interval)
        finally:
            self.stop.set()
            self._refresh_chats.set()
            if chats_thread is not None:
                chats_thread.join(timeout=3.0)
            if cmd_thread is not None:
                cmd_thread.join(timeout=3.0)
