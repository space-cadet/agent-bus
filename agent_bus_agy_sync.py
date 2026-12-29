#!/usr/bin/env python3
"""Refresh ~/.agent-bus/agy-desktop.json (0600) from Antigravity Desktop env.

Intended to be called from an Antigravity Desktop SessionStart hook so the
standalone agent_bus_host.py LaunchAgent always has the latest ephemeral
ANTIGRAVITY_LS_ADDRESS and ANTIGRAVITY_CSRF_TOKEN after a Desktop restart.

Never prints token values. Exits 0 silently when run outside Desktop.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path

_ADDR_RE = re.compile(r"^[A-Za-z0-9._-]+:[0-9]{1,5}$")


def default_state_path(base_dir: Path | None = None) -> Path:
    base = base_dir if base_dir is not None else Path.home() / ".agent-bus"
    return base / "agy-desktop.json"


def sync_agy_desktop(base_dir: Path | None = None) -> bool:
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not addr or not csrf:
        return False
    # Strip scheme if a caller ever supplies one.
    addr = re.sub(r"^https?://", "", addr).rstrip("/")
    if not _ADDR_RE.fullmatch(addr):
        return False

    target = default_state_path(base_dir)
    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    payload = {
        "ls_address": addr,
        "csrf_token": csrf,
        "updated_at": time.time(),
    }
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".agy-desktop.", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return True


def main() -> int:
    sync_agy_desktop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
