"""Server configuration and bootstrap secret persistence."""

from __future__ import annotations

import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_opt_bool(name: str) -> bool | None:
    raw = os.environ.get(name, "").strip().lower()
    if not raw or raw == "auto":
        return None
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return None


@dataclass
class ServerConfig:
    base_dir: Path
    db_path: Path
    public_url: str = ""
    cookie_secure: bool | None = None
    queue_ttl_sec: int = 86400
    lease_ttl_sec: int = 90
    chat_read_timeout_sec: int = 600
    read_write_timeout_sec: int = 1800
    worker_online_ttl_sec: int = 90
    host_online_ttl_sec: int = 180
    sweeper_interval_sec: float = 5.0
    max_a2a_hops_default: int = 6
    enable_compat_v1: bool = True
    hub_dir: Path | None = None

    @property
    def server_json_path(self) -> Path:
        return self.base_dir / "server.json"

    @classmethod
    def from_env(
        cls,
        *,
        base_dir: Path | str | None = None,
        db_path: Path | str | None = None,
        public_url: str | None = None,
        hub_dir: Path | str | None = None,
    ) -> "ServerConfig":
        raw_base = base_dir if base_dir is not None else os.environ.get("AGENT_HUB_BASE_DIR", "")
        resolved_base = (
            Path(raw_base).expanduser().resolve()
            if str(raw_base).strip()
            else (Path.home() / ".agent-hub").resolve()
        )
        raw_db = db_path if db_path is not None else os.environ.get("AGENT_HUB_DB_PATH", "")
        resolved_db = (
            Path(raw_db).expanduser().resolve()
            if str(raw_db).strip()
            else (resolved_base / "hub.sqlite").resolve()
        )
        env_public = public_url if public_url is not None else os.environ.get("AGENT_HUB_PUBLIC_URL", "")
        raw_hub_dir = hub_dir if hub_dir is not None else os.environ.get("AGENT_HUB_WEB_DIR", "")
        resolved_hub_dir = (
            Path(raw_hub_dir).expanduser().resolve()
            if str(raw_hub_dir).strip()
            else (Path(__file__).resolve().parents[2] / "hub").resolve()
        )
        return cls(
            base_dir=resolved_base,
            db_path=resolved_db,
            public_url=str(env_public).strip().rstrip("/"),
            cookie_secure=_env_opt_bool("AGENT_HUB_COOKIE_SECURE"),
            queue_ttl_sec=max(60, _env_int("AGENT_HUB_QUEUE_TTL_SEC", 86400)),
            lease_ttl_sec=max(10, _env_int("AGENT_HUB_LEASE_TTL_SEC", 90)),
            chat_read_timeout_sec=max(10, _env_int("AGENT_HUB_CHAT_READ_TIMEOUT_SEC", 600)),
            read_write_timeout_sec=max(10, _env_int("AGENT_HUB_READ_WRITE_TIMEOUT_SEC", 1800)),
            worker_online_ttl_sec=max(10, _env_int("AGENT_HUB_WORKER_ONLINE_TTL_SEC", 90)),
            host_online_ttl_sec=max(10, _env_int("AGENT_HUB_HOST_ONLINE_TTL_SEC", 180)),
            sweeper_interval_sec=max(0.2, _env_float("AGENT_HUB_SWEEPER_INTERVAL_SEC", 5.0)),
            enable_compat_v1=_env_opt_bool("AGENT_HUB_ENABLE_COMPAT_V1") is not False,
            hub_dir=resolved_hub_dir,
        )


def atomic_write_json_0600(path: Path, data: dict[str, Any]) -> None:
    """Atomically write JSON with restrictive 0600 permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}.{time.time_ns()}"
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def load_or_create_server_bootstrap(
    config: ServerConfig,
    *,
    session_secret: str | None = None,
    public_url: str | None = None,
) -> dict[str, Any]:
    """Load or initialize `<base_dir>/server.json` (0600)."""
    path = config.server_json_path
    data: dict[str, Any] = {}
    if path.exists():
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    changed = False
    if session_secret and not data.get("session_secret"):
        data["session_secret"] = session_secret
        changed = True
    elif not data.get("session_secret"):
        data["session_secret"] = secrets.token_urlsafe(32)
        changed = True
    desired_url = (
        public_url.strip().rstrip("/")
        if public_url is not None
        else (config.public_url or str(data.get("public_url", "")).strip().rstrip("/"))
    )
    if data.get("public_url", "") != desired_url and (public_url is not None or config.public_url or "public_url" not in data):
        data["public_url"] = desired_url
        changed = True
    if "created_at" not in data:
        data["created_at"] = time.time()
        changed = True
    if changed or not path.exists():
        atomic_write_json_0600(path, data)
    return data
