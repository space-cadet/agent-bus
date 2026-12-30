"""Pure-stdlib macOS launchd plist generation and lifecycle helpers for dev.agenthub.*."""

from __future__ import annotations

import os
import plistlib
import subprocess
from pathlib import Path
from typing import Any

DEFAULT_LAUNCH_AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"
DEFAULT_PATH = "/Users/deepak/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def plist_label_for(service: str) -> str:
    clean = str(service or "").strip().lower()
    if not clean or clean == "host":
        return "dev.agenthub.host"
    return f"dev.agenthub.{clean}"


def plist_path_for(service: str, plist_dir: Path | None = None) -> Path:
    directory = Path(plist_dir) if plist_dir is not None else DEFAULT_LAUNCH_AGENTS_DIR
    return directory / f"{plist_label_for(service)}.plist"


def render_launchd_plist(
    label: str,
    program_args: list[str],
    *,
    env: dict[str, str] | None = None,
    log_path: Path | str,
    working_directory: Path | str | None = None,
    throttle_interval: int = 30,
) -> bytes:
    env_vars = {"PATH": DEFAULT_PATH}
    if env:
        env_vars.update({str(k): str(v) for k, v in env.items()})
    payload: dict[str, Any] = {
        "Label": label,
        "ProgramArguments": [str(a) for a in program_args],
        "EnvironmentVariables": env_vars,
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": "Background",
        "ThrottleInterval": int(throttle_interval),
        "StandardOutPath": str(log_path),
        "StandardErrorPath": str(log_path),
    }
    if working_directory is not None:
        payload["WorkingDirectory"] = str(working_directory)
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML)


def write_launchd_plist(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".plist.tmp")
    tmp.write_bytes(data)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    return path


def restart_launchd_service(
    label: str,
    plist_path: Path,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    uid = os.getuid()
    domain = f"gui/{uid}"
    cmds = [
        ["launchctl", "bootout", f"{domain}/{label}"],
        ["launchctl", "bootstrap", domain, str(plist_path)],
        ["launchctl", "kickstart", "-k", f"{domain}/{label}"],
    ]
    if dry_run:
        return {"label": label, "plist": str(plist_path), "dry_run": True, "commands": cmds}
    subprocess.run(cmds[0], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    boot = subprocess.run(cmds[1], capture_output=True, text=True, check=False)
    kick = subprocess.run(cmds[2], capture_output=True, text=True, check=False)
    return {
        "label": label,
        "plist": str(plist_path),
        "ok": boot.returncode == 0 or kick.returncode == 0,
        "bootstrap_rc": boot.returncode,
        "kickstart_rc": kick.returncode,
        "error": (boot.stderr or kick.stderr or "").strip()[:240],
    }


def launchd_service_status(label: str) -> dict[str, Any]:
    uid = os.getuid()
    proc = subprocess.run(
        ["launchctl", "print", f"gui/{uid}/{label}"],
        capture_output=True,
        text=True,
        check=False,
    )
    loaded = proc.returncode == 0
    pid: int | None = None
    state = "unloaded"
    if loaded:
        state = "loaded"
        for line in proc.stdout.splitlines():
            s = line.strip()
            if s.startswith("pid = "):
                try:
                    pid = int(s.split("=", 1)[1].strip())
                except ValueError:
                    pass
            elif s.startswith("state = "):
                state = s.split("=", 1)[1].strip()
    return {"label": label, "loaded": loaded, "state": state, "pid": pid}
