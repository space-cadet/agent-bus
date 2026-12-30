"""Shared workspace resolution, file indexing, session fingerprints, and OS write locks."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator

from agent_hub.drivers.base import (
    DriverError,
    ExecutionCancelledError,
    SessionState,
    WorkspaceSpec,
    WorkspaceUnavailableError,
)

WORKSPACE_RANK = {"chat_only": 0, "read_only": 1, "read_write": 2}
WORKSPACE_BY_RANK = {0: "chat_only", 1: "read_only", 2: "read_write"}

MAX_WORKSPACE_INDEX_ENTRIES = 80
MAX_WORKSPACE_INDEX_CHARS = 2500
_WORKSPACE_SKIP_DIRS = {
    ".git",
    ".cache",
    ".bridges",
    ".gradle",
    ".idea",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    "build",
    "dist",
    "credentials",
}
_WORKSPACE_EXPAND_DIRS = (
    "memory-bank-events",
    "memory-bank",
    "manuscript",
    "paper",
    "docs",
    "tex",
)
_WORKSPACE_SKIP_NESTED = {"events", "archive", "templates", "protocols", "database"}


def _is_sensitive_name(name: str) -> bool:
    lower = name.lower()
    return (
        lower.startswith(".env")
        or lower in {"auth.json", "admin-auth.json", "devices.json", "agent-tokens.json", "server.json"}
        or lower.endswith((".pem", ".key", ".p12"))
    )


def summarize_workspace_files(
    root: Path | str,
    max_entries: int = MAX_WORKSPACE_INDEX_ENTRIES,
    max_chars: int = MAX_WORKSPACE_INDEX_CHARS,
) -> list[str]:
    base = Path(root)
    if not base.is_dir():
        return []
    entries: list[str] = []
    used = 0

    def add(rel: str) -> bool:
        nonlocal used
        if len(entries) >= max_entries:
            return False
        cost = len(rel) + 2
        if entries and used + cost > max_chars:
            return False
        entries.append(rel)
        used += cost
        return True

    def sorted_children(directory: Path) -> list[Path]:
        try:
            items = list(directory.iterdir())
        except OSError:
            return []
        items.sort(key=lambda p: (not p.is_dir(), p.name.lower()))
        return items

    top_dirs: list[Path] = []
    for child in sorted_children(base):
        name = child.name
        if name == ".DS_Store" or _is_sensitive_name(name):
            continue
        if child.is_dir():
            if name in _WORKSPACE_SKIP_DIRS:
                continue
            if not add(f"{name}/"):
                return entries
            top_dirs.append(child)
        else:
            if not add(name):
                return entries

    top_map = {d.name: d for d in top_dirs}
    for dirname in _WORKSPACE_EXPAND_DIRS:
        sub = top_map.get(dirname)
        if not sub:
            continue
        for child in sorted_children(sub):
            cname = child.name
            if cname == ".DS_Store" or _is_sensitive_name(cname):
                continue
            rel = f"{dirname}/{cname}"
            if child.is_dir():
                if cname in _WORKSPACE_SKIP_DIRS or cname in _WORKSPACE_SKIP_NESTED:
                    continue
                if not add(f"{rel}/"):
                    return entries
                for grand in sorted_children(child):
                    gname = grand.name
                    if gname == ".DS_Store" or _is_sensitive_name(gname) or grand.is_dir():
                        continue
                    if not add(f"{rel}/{gname}"):
                        return entries
            else:
                if not add(rel):
                    return entries
    return entries


def load_shared_workspaces(
    workspaces_path: Path | str | None,
    cache: dict[str, tuple[int, dict[str, Any]]] | None = None,
) -> dict[str, Any] | None:
    if not workspaces_path:
        return None
    p = Path(workspaces_path).expanduser()
    try:
        st = p.stat()
    except OSError:
        return None
    key = str(p)
    if cache is not None and key in cache and cache[key][0] == st.st_mtime_ns:
        return cache[key][1]
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if cache is not None:
        cache[key] = (st.st_mtime_ns, data)
    return data


def workspace_session_fingerprint(workspace: WorkspaceSpec | None) -> tuple[str, str]:
    if workspace and workspace.mode in ("read_only", "read_write") and workspace.path:
        return str(workspace.path), workspace.mode
    return "", "chat_only"


def session_matches_workspace(
    session: SessionState | None,
    workspace: WorkspaceSpec | None,
    *,
    auth_epoch: int | None = None,
    session_epoch: int | None = None,
) -> bool:
    if session is None or not session.session_id:
        return False
    cur_path, cur_mode = workspace_session_fingerprint(workspace)
    if session.workspace_path != cur_path or session.workspace_mode != cur_mode:
        return False
    if auth_epoch is not None and session.auth_epoch != int(auth_epoch):
        return False
    if session_epoch is not None and session.session_epoch != int(session_epoch):
        return False
    return True


def resolve_workspace(
    cfg: dict[str, Any],
    project_id: str | None,
    *,
    vps_access: str | None = None,
    shared_registry: dict[str, Any] | None = None,
) -> WorkspaceSpec | None:
    if not project_id or vps_access == "chat_only":
        return None
    if vps_access is not None and vps_access not in ("read_only", "read_write"):
        raise ValueError(f"Unsupported workspace mode for {project_id}: {vps_access}")

    mapping = cfg.get("project_workspaces")
    local_entry = mapping.get(project_id) if isinstance(mapping, dict) else None
    entry: Any = None
    from_shared = False

    if vps_access in ("read_only", "read_write"):
        projects = shared_registry.get("projects") if isinstance(shared_registry, dict) else None
        shared_entry = projects.get(project_id) if isinstance(projects, dict) else None
        if isinstance(shared_entry, dict):
            ceiling = str(shared_entry.get("max_mode") or shared_registry.get("max_mode") or "read_only").strip()
            if ceiling not in WORKSPACE_RANK:
                raise ValueError(f"Unsupported host max_mode for {project_id}: {ceiling}")
            eff_rank = min(WORKSPACE_RANK[vps_access], WORKSPACE_RANK[ceiling])
            if eff_rank == 0:
                return None
            if shared_entry.get("available") is False:
                raise WorkspaceUnavailableError(f"Workspace unavailable on host for {project_id}")
            entry = {"path": shared_entry.get("path"), "mode": WORKSPACE_BY_RANK[eff_rank]}
            from_shared = True
        elif local_entry is not None:
            entry = local_entry
        else:
            raise WorkspaceUnavailableError(f"Workspace not discovered on host for {project_id}")
    else:
        entry = local_entry
        if entry is None:
            return None

    if isinstance(entry, str):
        raw_path, mode = entry, "read_only"
    elif isinstance(entry, dict):
        raw_path = entry.get("path")
        mode = str(entry.get("mode") or "read_only").strip()
    else:
        raise ValueError(f"Invalid project_workspaces entry for {project_id}")
    if mode not in ("read_only", "read_write"):
        raise ValueError(f"Unsupported workspace mode for {project_id}: {mode}")
    if vps_access is not None and not from_shared:
        eff_rank = min(WORKSPACE_RANK[vps_access], WORKSPACE_RANK[mode])
        if eff_rank == 0:
            return None
        mode = WORKSPACE_BY_RANK[eff_rank]
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError(f"Missing workspace path for {project_id}")
    path = Path(raw_path).expanduser().resolve()
    if not path.is_dir():
        raise WorkspaceUnavailableError(f"Workspace directory not found for {project_id}")
    return WorkspaceSpec(path=str(path), mode=mode, source="shared" if from_shared else "local")


@contextlib.contextmanager
def workspace_write_lock(
    lock_dir: Path,
    workspace_path: str,
    *,
    cancel_event: threading.Event | None = None,
    lease_expires_at_fn: Callable[[], float] | None = None,
) -> Iterator[None]:
    """Acquire an OS-level exclusive flock per workspace path for read_write turns."""
    lock_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    key = hashlib.sha256(str(Path(workspace_path).resolve()).encode("utf-8")).hexdigest()
    lock_path = lock_dir / f"{key}.lock"
    fh = lock_path.open("a")
    acquired = False
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise ExecutionCancelledError("Workspace access revoked or job cancelled")
            if lease_expires_at_fn is not None and (time.time() + 5.0) >= lease_expires_at_fn():
                raise DriverError("timeout", "lease_expired", "Job lease expired while waiting for workspace lock", pre_execution=True)
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if cancel_event is not None:
                    cancel_event.wait(0.1)
                else:
                    time.sleep(0.1)
        yield
    finally:
        if acquired:
            with contextlib.suppress(OSError):
                fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()
