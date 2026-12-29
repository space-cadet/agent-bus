"""Host-local project discovery, shared workspace registry, and VPS catalog sync.

Runs on a workstation (e.g. Mac) with zero third-party dependencies. Owns local
filesystem truth: scan roots, slug -> path mapping, external-volume availability,
and the host-side capability ceiling. Raw filesystem paths stay local in
~/.agent-bus/workspaces.json and are never sent to the VPS.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import signal
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_SCAN_ROOTS = [
    "~/code",
    "/Volumes/Data/owncloud/root/research/articles",
]
DEFAULT_SCAN_INTERVAL = 60
ALLOWED_HOST_MODES = ("chat_only", "read_only", "read_write")
USER_AGENT = "agent-bus-host/1.0"
_SKIP_DIR_NAMES = {
    ".git",
    ".cache",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    "build",
    "dist",
    ".Trash",
    ".Spotlight-V100",
    ".fseventsd",
}
_LATEX_SUBDIRS = ("manuscript", "paper", "tex", "draft")


def default_base_dir() -> Path:
    return Path(os.environ.get("AGENT_BUS_BASE_DIR", "~/.agent-bus")).expanduser()


def default_config_path() -> Path:
    return default_base_dir() / "host.json"


def atomic_write_json(path: Path, data: dict, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def slugify(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", raw.strip().lower()).strip("-")
    if not cleaned:
        return "project"
    if not cleaned[0].isalnum():
        cleaned = "p-" + cleaned
    return cleaned[:120]


def normalize_scan_root(entry) -> dict:
    if isinstance(entry, str):
        raw_path, depth = entry, 1
    elif isinstance(entry, dict):
        raw_path = entry.get("path", "")
        depth = int(entry.get("depth", 1))
    else:
        raise ValueError(f"Invalid scan_roots entry: {entry!r}")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("Scan root path must be a non-empty string")
    depth = max(1, min(3, depth))
    return {"path": str(Path(raw_path).expanduser()), "depth": depth}


def normalize_pinned_project(entry) -> dict:
    if isinstance(entry, str):
        p = Path(entry).expanduser()
        return {"path": str(p), "name": p.name, "slug": slugify(p.name)}
    if isinstance(entry, dict):
        raw_path = entry.get("path", "")
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError("Pinned project path must be a non-empty string")
        p = Path(raw_path).expanduser()
        display = str(entry.get("name") or p.name).strip() or p.name
        slug = slugify(str(entry.get("slug") or display))
        return {"path": str(p), "name": display, "slug": slug}
    raise ValueError(f"Invalid pinned_projects entry: {entry!r}")


def detect_indicators(directory: Path) -> dict[str, bool]:
    has_git = (directory / ".git").exists()
    has_memory_bank = (directory / "memory-bank").is_dir() or (
        directory / "memory-bank-events"
    ).is_dir()
    has_package_json = (directory / "package.json").is_file()
    has_pyproject = (directory / "pyproject.toml").is_file()
    has_latex = False
    try:
        for child in directory.iterdir():
            if child.is_file() and child.suffix.lower() == ".tex":
                has_latex = True
                break
        if not has_latex:
            for sub in _LATEX_SUBDIRS:
                sub_dir = directory / sub
                if sub_dir.is_dir():
                    for child in sub_dir.iterdir():
                        if child.is_file() and child.suffix.lower() == ".tex":
                            has_latex = True
                            break
                if has_latex:
                    break
    except OSError:
        pass
    return {
        "has_git": has_git,
        "has_memory_bank": has_memory_bank,
        "has_package_json": has_package_json,
        "has_pyproject": has_pyproject,
        "has_latex": has_latex,
    }


def _scan_dir_candidates(root: Path, depth: int) -> list[tuple[Path, dict[str, bool]]]:
    found: list[tuple[Path, dict[str, bool]]] = []
    resolved_root = root.resolve()

    def walk(cur: Path, remaining: int) -> None:
        try:
            children = sorted(
                (c for c in cur.iterdir() if not c.is_symlink() and c.is_dir()),
                key=lambda p: p.name.lower(),
            )
        except OSError:
            return
        for child in children:
            if child.name.startswith(".") or child.name in _SKIP_DIR_NAMES:
                continue
            try:
                resolved = child.resolve()
            except OSError:
                continue
            if not resolved.is_relative_to(resolved_root):
                continue
            indicators = detect_indicators(resolved)
            if any(indicators.values()):
                found.append((resolved, indicators))
            elif remaining > 1:
                walk(resolved, remaining - 1)

    walk(resolved_root, depth)
    return found


def load_existing_registry(workspaces_path: Path) -> dict:
    if not workspaces_path.is_file():
        return {}
    try:
        data = json.loads(workspaces_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def scan_projects(cfg: dict, prior_registry: dict | None = None, now: float | None = None) -> dict:
    now_ts = float(time.time() if now is None else now)
    host_id = str(cfg.get("host_id") or "mac1").strip()
    label = str(cfg.get("label") or host_id).strip()
    max_mode = str(cfg.get("max_mode") or "read_only").strip()
    if max_mode not in ALLOWED_HOST_MODES:
        raise ValueError(f"Unsupported host max_mode: {max_mode}")

    prior_projects = (
        prior_registry.get("projects", {})
        if isinstance(prior_registry, dict) and isinstance(prior_registry.get("projects"), dict)
        else {}
    )
    prior_by_path: dict[str, dict] = {}
    for slug, entry in prior_projects.items():
        if isinstance(entry, dict) and isinstance(entry.get("path"), str):
            prior_by_path[entry["path"]] = dict(entry, slug=slug)

    discovered_records: list[dict] = []
    seen_paths: set[str] = set()

    # 1. Pinned projects always remain in the registry, reflecting live mount availability.
    for raw_pin in cfg.get("pinned_projects") or []:
        pin = normalize_pinned_project(raw_pin)
        p = Path(pin["path"])
        available = p.is_dir()
        resolved = str(p.resolve()) if available else pin["path"]
        prior = prior_by_path.get(resolved) or prior_by_path.get(pin["path"])
        indicators = (
            detect_indicators(Path(resolved))
            if available
            else dict((prior or {}).get("indicators") or {})
        )
        seen_paths.add(resolved)
        discovered_records.append(
            {
                "preferred_slug": pin["slug"],
                "prior_slug": (prior or {}).get("slug") or "",
                "name": pin["name"],
                "path": resolved,
                "scan_root": "",
                "pinned": True,
                "available": available,
                "max_mode": max_mode,
                "indicators": indicators,
                "last_seen_at": now_ts if available else float((prior or {}).get("last_seen_at") or now_ts),
            }
        )

    # 2. Scan configured roots. Unmounted roots retain prior entries marked available=False.
    for raw_root in cfg.get("scan_roots") or []:
        root_spec = normalize_scan_root(raw_root)
        root_path = Path(root_spec["path"])
        root_str = str(root_path)
        if not root_path.is_dir():
            for p_str, prior in sorted(prior_by_path.items()):
                if prior.get("scan_root") == root_str and p_str not in seen_paths:
                    seen_paths.add(p_str)
                    prior_slug = prior.get("slug") or slugify(prior.get("name") or Path(p_str).name)
                    discovered_records.append(
                        {
                            "preferred_slug": prior_slug,
                            "prior_slug": prior_slug,
                            "name": prior.get("name") or Path(p_str).name,
                            "path": p_str,
                            "scan_root": root_str,
                            "pinned": False,
                            "available": False,
                            "max_mode": max_mode,
                            "indicators": dict(prior.get("indicators") or {}),
                            "last_seen_at": float(prior.get("last_seen_at") or now_ts),
                        }
                    )
            continue

        resolved_root = str(root_path.resolve())
        for proj_path, indicators in _scan_dir_candidates(root_path.resolve(), root_spec["depth"]):
            p_str = str(proj_path)
            if p_str in seen_paths:
                continue
            seen_paths.add(p_str)
            prior = prior_by_path.get(p_str)
            prior_slug = (prior or {}).get("slug") or ""
            discovered_records.append(
                {
                    "preferred_slug": prior_slug or slugify(proj_path.name),
                    "prior_slug": prior_slug,
                    "name": proj_path.name,
                    "path": p_str,
                    "scan_root": root_str,
                    "resolved_root": resolved_root,
                    "pinned": False,
                    "available": True,
                    "max_mode": max_mode,
                    "indicators": indicators,
                    "last_seen_at": now_ts,
                }
            )

    # 3. Two-pass slug assignment: reserve all existing slugs first so adding a
    # new project in an earlier scan root can never steal a previously registered slug.
    projects_out: dict[str, dict] = {}
    used_slugs: set[str] = set()

    def _record_entry(slug: str, rec: dict) -> dict:
        return {
            "slug": slug,
            "name": rec["name"],
            "path": rec["path"],
            "scan_root": rec["scan_root"],
            "pinned": bool(rec["pinned"]),
            "available": bool(rec["available"]),
            "max_mode": rec["max_mode"],
            "indicators": rec["indicators"],
            "last_seen_at": rec["last_seen_at"],
        }

    new_records: list[dict] = []
    for rec in discovered_records:
        pslug = slugify(rec["prior_slug"]) if rec.get("prior_slug") else ""
        if pslug and pslug not in used_slugs:
            used_slugs.add(pslug)
            projects_out[pslug] = _record_entry(pslug, rec)
        else:
            new_records.append(rec)

    # Reserve disappeared/renamed prior slugs BEFORE assigning slugs to newly
    # discovered records so a new unrelated folder with the same basename can
    # never silently inherit an existing project's slug/permissions.
    for prior_slug, entry in sorted(prior_projects.items()):
        if not isinstance(entry, dict):
            continue
        p_str = entry.get("path")
        if not isinstance(p_str, str) or p_str in seen_paths:
            continue
        norm_slug = slugify(prior_slug)
        if norm_slug in used_slugs:
            continue
        used_slugs.add(norm_slug)
        projects_out[norm_slug] = {
            "slug": norm_slug,
            "name": str(entry.get("name") or norm_slug),
            "path": p_str,
            "scan_root": str(entry.get("scan_root") or ""),
            "pinned": bool(entry.get("pinned", False)),
            "available": False,
            "max_mode": max_mode,
            "indicators": dict(entry.get("indicators") or {}),
            "last_seen_at": float(entry.get("last_seen_at") or now_ts),
        }

    for rec in new_records:
        base_slug = slugify(rec["preferred_slug"])
        slug = base_slug
        if slug in used_slugs:
            parent_hint = slugify(Path(rec["path"]).parent.name)
            candidate = f"{base_slug}-{parent_hint}"[:120]
            if candidate not in used_slugs:
                slug = candidate
            else:
                idx = 2
                while f"{base_slug}-{idx}" in used_slugs:
                    idx += 1
                slug = f"{base_slug}-{idx}"
        used_slugs.add(slug)
        projects_out[slug] = _record_entry(slug, rec)

    return {
        "version": 1,
        "host_id": host_id,
        "label": label,
        "max_mode": max_mode,
        "updated_at": now_ts,
        "projects": projects_out,
    }


def build_vps_catalog_payload(registry: dict) -> dict:
    """Strip host-local filesystem paths before sending catalog metadata to VPS."""
    projects = []
    for slug, entry in sorted((registry.get("projects") or {}).items()):
        scan_root = str(entry.get("scan_root") or "")
        root_label = Path(scan_root).name if scan_root else ("pinned" if entry.get("pinned") else "")
        projects.append(
            {
                "slug": slug,
                "name": str(entry.get("name") or slug),
                "root_label": root_label,
                "available": bool(entry.get("available")),
                "max_mode": str(entry.get("max_mode") or registry.get("max_mode") or "read_only"),
                "indicators": dict(entry.get("indicators") or {}),
            }
        )
    return {
        "host_id": registry["host_id"],
        "label": registry.get("label") or registry["host_id"],
        "max_mode": registry.get("max_mode") or "read_only",
        "projects": projects,
    }


def _http_json(url: str, body: dict, token: str, timeout: int = 20) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _resolve_admin_token(cfg: dict) -> str:
    env_tok = os.environ.get("AGENT_BUS_ADMIN_TOKEN") or os.environ.get("AGENT_BUS_TOKEN")
    if env_tok:
        return env_tok.strip()
    admin_path = Path(
        cfg.get("admin_token_file") or (default_base_dir() / "admin-auth.json")
    ).expanduser()
    if admin_path.is_file():
        data = json.loads(admin_path.read_text(encoding="utf-8"))
        tok = str(data.get("token") or "").strip()
        if tok:
            return tok
    raise RuntimeError(
        "Host not enrolled yet and no admin token found (set AGENT_BUS_ADMIN_TOKEN or ~/.agent-bus/admin-auth.json)"
    )


def ensure_host_credential(cfg: dict) -> str:
    state_path = Path(
        cfg.get("state_file")
        or (default_base_dir() / ".bridges" / f"host-{cfg.get('host_id', 'mac1')}.json")
    ).expanduser()
    if state_path.is_file():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        cred = str(state.get("credential") or "").strip()
        if cred:
            return cred
    server_url = str(cfg.get("server_url") or os.environ.get("AGENT_BUS_URL") or "").rstrip("/")
    if not server_url:
        raise RuntimeError("Missing server_url in host.json (or AGENT_BUS_URL)")
    admin_token = _resolve_admin_token(cfg)
    payload = {
        "host_id": cfg.get("host_id", "mac1"),
        "label": cfg.get("label", cfg.get("host_id", "mac1")),
        "max_mode": cfg.get("max_mode", "read_only"),
    }
    res = _http_json(f"{server_url}/api/hosts/register", payload, admin_token)
    cred = str(res["credential"])
    atomic_write_json(
        state_path,
        {"host_id": payload["host_id"], "credential": cred, "enrolled_at": time.time()},
        mode=0o600,
    )
    return cred


def sync_once(config_path: Path, push: bool = True) -> dict:
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    workspaces_path = Path(
        cfg.get("workspaces_file") or (default_base_dir() / "workspaces.json")
    ).expanduser()
    prior = load_existing_registry(workspaces_path)
    registry = scan_projects(cfg, prior_registry=prior)
    atomic_write_json(workspaces_path, registry, mode=0o600)
    pushed = False
    server_url = str(cfg.get("server_url") or os.environ.get("AGENT_BUS_URL") or "").rstrip("/")
    if push and server_url:
        cred = ensure_host_credential(cfg)
        payload = build_vps_catalog_payload(registry)
        _http_json(f"{server_url}/api/hosts/{registry['host_id']}/catalog", payload, cred)
        pushed = True
    return {
        "host_id": registry["host_id"],
        "workspaces_file": str(workspaces_path),
        "total": len(registry["projects"]),
        "available": sum(1 for p in registry["projects"].values() if p["available"]),
        "pushed": pushed,
    }


def _load_or_default_config(config_path: Path) -> dict:
    if config_path.is_file():
        return json.loads(config_path.read_text(encoding="utf-8"))
    base = default_base_dir()
    return {
        "host_id": "mac1",
        "label": "Mac",
        "server_url": os.environ.get("AGENT_BUS_URL", "https://quantumofgravity.com/agent-bus-api"),
        "scan_roots": list(DEFAULT_SCAN_ROOTS),
        "pinned_projects": [],
        "max_mode": "read_only",
        "scan_interval_sec": DEFAULT_SCAN_INTERVAL,
        "workspaces_file": str(base / "workspaces.json"),
        "state_file": str(base / ".bridges" / "host-mac1.json"),
    }


def cmd_init(args) -> int:
    cfg = _load_or_default_config(args.config)
    if args.host_id:
        cfg["host_id"] = args.host_id
        cfg["state_file"] = str(default_base_dir() / ".bridges" / f"host-{args.host_id}.json")
    if args.label:
        cfg["label"] = args.label
    if args.server_url:
        cfg["server_url"] = args.server_url.rstrip("/")
    if args.root:
        cfg["scan_roots"] = [str(Path(r).expanduser()) for r in args.root]
    atomic_write_json(args.config, cfg, mode=0o600)
    print(json.dumps({"config": str(args.config), "host_id": cfg["host_id"], "scan_roots": cfg["scan_roots"]}))
    return 0


def cmd_add_root(args) -> int:
    cfg = _load_or_default_config(args.config)
    target = str(Path(args.path).expanduser())
    roots = list(cfg.get("scan_roots") or [])
    entry = {"path": target, "depth": args.depth} if args.depth > 1 else target
    existing = [normalize_scan_root(r)["path"] for r in roots]
    if target in existing:
        roots[existing.index(target)] = entry
    else:
        roots.append(entry)
    cfg["scan_roots"] = roots
    atomic_write_json(args.config, cfg, mode=0o600)
    res = sync_once(args.config, push=not args.no_push)
    print(json.dumps({"scan_roots": roots, "sync": res}))
    return 0


def cmd_remove_root(args) -> int:
    cfg = _load_or_default_config(args.config)
    target = str(Path(args.path).expanduser())
    roots = [
        r for r in (cfg.get("scan_roots") or []) if normalize_scan_root(r)["path"] != target
    ]
    cfg["scan_roots"] = roots
    atomic_write_json(args.config, cfg, mode=0o600)
    res = sync_once(args.config, push=not args.no_push)
    print(json.dumps({"scan_roots": roots, "sync": res}))
    return 0


def cmd_add_project(args) -> int:
    cfg = _load_or_default_config(args.config)
    p = Path(args.path).expanduser()
    pin = {
        "path": str(p),
        "name": args.name or p.name,
        "slug": slugify(args.slug or args.name or p.name),
    }
    pins = [
        x for x in (cfg.get("pinned_projects") or [])
        if normalize_pinned_project(x)["path"] != pin["path"]
    ]
    pins.append(pin)
    cfg["pinned_projects"] = pins
    atomic_write_json(args.config, cfg, mode=0o600)
    res = sync_once(args.config, push=not args.no_push)
    print(json.dumps({"pinned": pin, "sync": res}))
    return 0


def cmd_remove_project(args) -> int:
    cfg = _load_or_default_config(args.config)
    needle_path = str(Path(args.target).expanduser())
    needle_slug = slugify(args.target)
    pins = []
    for x in cfg.get("pinned_projects") or []:
        norm = normalize_pinned_project(x)
        if norm["path"] == needle_path or norm["slug"] == needle_slug:
            continue
        pins.append(x)
    cfg["pinned_projects"] = pins
    atomic_write_json(args.config, cfg, mode=0o600)
    res = sync_once(args.config, push=not args.no_push)
    print(json.dumps({"pinned_projects": pins, "sync": res}))
    return 0


def cmd_forget_project(args) -> int:
    cfg = _load_or_default_config(args.config)
    workspaces_path = Path(
        cfg.get("workspaces_file") or (default_base_dir() / "workspaces.json")
    ).expanduser()
    slug = slugify(args.slug)
    prior = load_existing_registry(workspaces_path)
    projects = dict(prior.get("projects") or {})
    removed = projects.pop(slug, None) is not None
    if removed:
        prior["projects"] = projects
        atomic_write_json(workspaces_path, prior, mode=0o600)
    res = sync_once(args.config, push=not args.no_push)
    print(json.dumps({"forgotten": slug, "removed": removed, "sync": res}))
    return 0


def cmd_set_ceiling(args) -> int:
    mode = str(args.mode).strip()
    if mode not in ALLOWED_HOST_MODES:
        raise ValueError(f"Unsupported host max_mode: {mode} (choose from {', '.join(ALLOWED_HOST_MODES)})")
    cfg = _load_or_default_config(args.config)
    cfg["max_mode"] = mode
    atomic_write_json(args.config, cfg, mode=0o600)
    res = sync_once(args.config, push=not args.no_push)
    print(json.dumps({"max_mode": mode, "sync": res}))
    return 0


def cmd_scan(args) -> int:
    res = sync_once(args.config, push=not args.no_push)
    print(json.dumps(res))
    return 0


def _http_get_json(url: str, token: str, timeout: int = 30) -> dict:
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Authorization": f"Bearer {token}",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def sync_app_chats_once(cfg: dict, base_dir: Path | None = None, push: bool = True) -> dict:
    import agent_bus_app_chats as app_chats

    bdir = base_dir if base_dir is not None else default_base_dir()
    payload = app_chats.collect_all_app_chats(bdir)
    pushed = False
    if push and cfg.get("server_url"):
        host_id = str(cfg["host_id"])
        server_url = str(cfg["server_url"]).rstrip("/")
        cred = ensure_host_credential(cfg)
        _http_json(f"{server_url}/api/hosts/{host_id}/app-chats", payload, cred, timeout=20)
        pushed = True
    return {"total": len(payload["chats"]), "status": payload["status"], "pushed": pushed}


def _host_command_loop(config_path: Path, stop: threading.Event, refresh_event: threading.Event) -> None:
    import agent_bus_app_chats as app_chats

    while not stop.is_set():
        try:
            cfg = json.loads(config_path.read_text(encoding="utf-8"))
            server_url = str(cfg.get("server_url") or "").rstrip("/")
            host_id = str(cfg.get("host_id") or "")
            if not server_url or not host_id:
                stop.wait(10)
                continue
            cred = ensure_host_credential(cfg)
            res = _http_get_json(
                f"{server_url}/api/hosts/{host_id}/commands/next?wait=18",
                cred,
                timeout=28,
            )
            cmd = res.get("command")
            if not isinstance(cmd, dict):
                continue
            cid = int(cmd["id"])
            app = str(cmd.get("app") or "")
            action = str(cmd.get("action") or "")
            payload = cmd.get("payload") if isinstance(cmd.get("payload"), dict) else {}
            try:
                out = app_chats.execute_app_chat_action(default_base_dir(), app, action, payload)
                if action == "refresh":
                    _http_json(f"{server_url}/api/hosts/{host_id}/app-chats", out, cred, timeout=20)
                _http_json(
                    f"{server_url}/api/hosts/{host_id}/commands/{cid}/result",
                    {"ok": True, "result": out},
                    cred,
                    timeout=20,
                )
                if action in ("start", "send", "stop", "archive", "rename"):
                    refresh_event.set()
            except Exception as exc:
                with contextlib.suppress(Exception):
                    _http_json(
                        f"{server_url}/api/hosts/{host_id}/commands/{cid}/result",
                        {"ok": False, "error": str(exc)[:280]},
                        cred,
                        timeout=15,
                    )
        except Exception as exc:
            print(f"Host command loop error: {exc}", file=sys.stderr, flush=True)
            stop.wait(5)


def _app_chats_sync_loop(config_path: Path, stop: threading.Event, refresh_event: threading.Event) -> None:
    while not stop.is_set():
        interval = 60
        try:
            cfg = json.loads(config_path.read_text(encoding="utf-8"))
            interval = max(20, int(cfg.get("app_chats_interval_sec", 60)))
            res = sync_app_chats_once(cfg, push=True)
            print(
                f"Host app-chats: {res['total']} chats synced (pushed={res['pushed']})",
                file=sys.stderr,
                flush=True,
            )
        except Exception as exc:
            print(f"Host app-chats sync error: {exc}", file=sys.stderr, flush=True)
        refresh_event.wait(interval)
        refresh_event.clear()


def cmd_sync_agy_desktop(_args) -> int:
    import agent_bus_agy_sync

    ok = agent_bus_agy_sync.sync_agy_desktop()
    print(json.dumps({"synced": ok}))
    return 0


def cmd_serve(args) -> int:
    stop = threading.Event()
    refresh_chats = threading.Event()

    def _stop(_sig, _frame):
        stop.set()
        refresh_chats.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    chats_thread = None
    cmd_thread = None
    if not args.no_push:
        chats_thread = threading.Thread(
            target=_app_chats_sync_loop,
            args=(args.config, stop, refresh_chats),
            daemon=True,
        )
        cmd_thread = threading.Thread(
            target=_host_command_loop,
            args=(args.config, stop, refresh_chats),
            daemon=True,
        )
        chats_thread.start()
        cmd_thread.start()

    while not stop.is_set():
        interval = DEFAULT_SCAN_INTERVAL
        try:
            cfg = json.loads(args.config.read_text(encoding="utf-8"))
            interval = max(10, int(cfg.get("scan_interval_sec", DEFAULT_SCAN_INTERVAL)))
            res = sync_once(args.config, push=not args.no_push)
            print(
                f"Host {res['host_id']}: {res['available']}/{res['total']} workspaces available (pushed={res['pushed']})",
                file=sys.stderr,
                flush=True,
            )
        except Exception as exc:
            print(f"Host sync error: {exc}", file=sys.stderr, flush=True)
        stop.wait(interval)
    if chats_thread is not None:
        chats_thread.join(timeout=3)
    if cmd_thread is not None:
        cmd_thread.join(timeout=3)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", type=Path, default=default_config_path())
    sub = p.add_subparsers(dest="cmd", required=True)

    s_init = sub.add_parser("init", help="Create or update host.json")
    s_init.add_argument("--host-id")
    s_init.add_argument("--label")
    s_init.add_argument("--server-url")
    s_init.add_argument("--root", action="append", help="Scan root directory (repeatable)")
    s_init.set_defaults(func=cmd_init)

    s_add_root = sub.add_parser("add-root", help="Add a parent folder to scan_roots")
    s_add_root.add_argument("path")
    s_add_root.add_argument("--depth", type=int, default=1)
    s_add_root.add_argument("--no-push", action="store_true")
    s_add_root.set_defaults(func=cmd_add_root)

    s_rm_root = sub.add_parser("remove-root", help="Remove a folder from scan_roots")
    s_rm_root.add_argument("path")
    s_rm_root.add_argument("--no-push", action="store_true")
    s_rm_root.set_defaults(func=cmd_remove_root)

    s_add_proj = sub.add_parser("add-project", help="Pin a single project directory")
    s_add_proj.add_argument("path")
    s_add_proj.add_argument("--slug")
    s_add_proj.add_argument("--name")
    s_add_proj.add_argument("--no-push", action="store_true")
    s_add_proj.set_defaults(func=cmd_add_project)

    s_rm_proj = sub.add_parser("remove-project", help="Unpin a single project directory")
    s_rm_proj.add_argument("target")
    s_rm_proj.add_argument("--no-push", action="store_true")
    s_rm_proj.set_defaults(func=cmd_remove_project)

    s_forget = sub.add_parser("forget-project", help="Release a retired/missing project slug from workspaces.json")
    s_forget.add_argument("slug")
    s_forget.add_argument("--no-push", action="store_true")
    s_forget.set_defaults(func=cmd_forget_project)

    s_ceil = sub.add_parser("set-ceiling", help="Set host maximum workspace access mode (chat_only|read_only|read_write)")
    s_ceil.add_argument("mode", choices=list(ALLOWED_HOST_MODES))
    s_ceil.add_argument("--no-push", action="store_true")
    s_ceil.set_defaults(func=cmd_set_ceiling)

    s_scan = sub.add_parser("scan", help="Run one project discovery scan and sync")
    s_scan.add_argument("--once", action="store_true", help="Compatibility flag (scan runs once)")
    s_scan.add_argument("--no-push", action="store_true")
    s_scan.set_defaults(func=cmd_scan)

    s_serve = sub.add_parser("serve", help="Run periodic host discovery & VPS sync loop")
    s_serve.add_argument("--no-push", action="store_true")
    s_serve.set_defaults(func=cmd_serve)

    s_agy = sub.add_parser("sync-agy-desktop", help="Write ANTIGRAVITY_LS_ADDRESS/CSRF token to ~/.agent-bus/agy-desktop.json (0600)")
    s_agy.set_defaults(func=cmd_sync_agy_desktop)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
