"""Refresh ~/.agent-hub/agy-desktop.json (0600) from Antigravity Desktop SessionStart env."""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

from agent_hub.clients.http import atomic_write_json, default_base_dir

_ADDR_RE = re.compile(r"^[A-Za-z0-9._-]+:[0-9]{1,5}$")


def default_state_path(base_dir: Path | str | None = None) -> Path:
    return default_base_dir(base_dir) / "agy-desktop.json"


def sync_agy_desktop(base_dir: Path | str | None = None) -> bool:
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not addr or not csrf:
        return False
    addr = re.sub(r"^https?://", "", addr).rstrip("/")
    if not _ADDR_RE.fullmatch(addr):
        return False
    target = default_state_path(base_dir)
    payload = {
        "ls_address": addr,
        "csrf_token": csrf,
        "updated_at": time.time(),
    }
    atomic_write_json(target, payload, mode=0o600)
    return True


def main() -> int:
    sync_agy_desktop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
