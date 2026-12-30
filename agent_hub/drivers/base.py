"""Base contracts and cancellable subprocess runner for pluggable Agent Hub v3 drivers."""

from __future__ import annotations

import contextlib
import datetime
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class DriverError(RuntimeError):
    """Structured, secret-free failure emitted by an agent driver."""

    def __init__(
        self,
        error_class: str,
        error_code: str,
        public_message: str,
        *,
        pre_execution: bool = False,
        retry_after: float | None = None,
        preserve_session: bool = False,
    ) -> None:
        super().__init__(public_message)
        self.error_class = error_class
        self.error_code = error_code
        self.public_message = " ".join(str(public_message or error_class).split())[:280]
        self.pre_execution = bool(pre_execution)
        self.retry_after = float(retry_after) if retry_after is not None else None
        self.preserve_session = bool(preserve_session)


class ExecutionCancelledError(DriverError):
    """Raised when an active subprocess is cancelled due to revocation or owner cancel."""

    def __init__(self, message: str = "Workspace access revoked or job cancelled") -> None:
        super().__init__(
            error_class="revoked",
            error_code="cancelled",
            public_message=message,
            preserve_session=False,
        )


class WorkspaceUnavailableError(DriverError):
    """Raised when a mapped local workspace directory is missing or unmounted."""

    def __init__(self, message: str = "Workspace unavailable (directory not found or unmounted)") -> None:
        super().__init__(
            error_class="workspace_unavailable",
            error_code="workspace_unavailable",
            public_message=message,
            pre_execution=True,
        )


@dataclass(frozen=True)
class WorkspaceSpec:
    path: str
    mode: str  # "read_only" | "read_write"
    source: str = "shared"


@dataclass
class SessionState:
    driver: str
    session_id: str
    workspace_path: str = ""
    workspace_mode: str = "chat_only"
    auth_epoch: int | None = None
    session_epoch: int | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "driver": self.driver,
            "id": self.session_id,
            "workspace_path": self.workspace_path,
            "workspace_mode": self.workspace_mode,
        }
        if self.auth_epoch is not None:
            out["workspace_auth_epoch"] = int(self.auth_epoch)
        if self.session_epoch is not None:
            out["session_epoch"] = int(self.session_epoch)
        return out

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "SessionState | None":
        if not isinstance(raw, dict) or not raw.get("id"):
            return None
        auth_ep = raw.get("workspace_auth_epoch")
        sess_ep = raw.get("session_epoch")
        return cls(
            driver=str(raw.get("driver") or ""),
            session_id=str(raw["id"]),
            workspace_path=str(raw.get("workspace_path") or ""),
            workspace_mode=str(raw.get("workspace_mode") or "chat_only"),
            auth_epoch=int(auth_ep) if auth_ep is not None else None,
            session_epoch=int(sess_ep) if sess_ep is not None else None,
        )


@dataclass
class DriverTurnRequest:
    prompt: str
    timeout_sec: int
    cwd: Path | None = None
    workspace: WorkspaceSpec | None = None
    session: SessionState | None = None
    cancel_event: threading.Event | None = None


@dataclass
class DriverTurnResult:
    text: str
    session_id: str | None = None
    model: str = ""
    duration_sec: float | None = None
    usage: dict[str, Any] | None = None
    rate_limits: dict[str, Any] | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def parse_iso_or_epoch(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)
    if isinstance(value, str) and value.strip():
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        with contextlib.suppress(ValueError):
            dt = datetime.datetime.fromisoformat(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return dt.timestamp()
    return None


def quota_label_for_window(mins: int | None) -> str:
    if mins == 300:
        return "5h window"
    if mins == 10080:
        return "7d window"
    if isinstance(mins, int) and mins > 0:
        if mins % 1440 == 0:
            return f"{mins // 1440}d window"
        if mins % 60 == 0:
            return f"{mins // 60}h window"
        return f"{mins}m window"
    return "Quota"


def parse_rate_limits_dict(rate_limits: Any) -> list[dict[str, Any]]:
    """Normalize Codex/Claude rate_limits dicts into bounded quota entries."""
    if not isinstance(rate_limits, dict):
        return []
    out: list[dict[str, Any]] = []
    for key in ("primary", "secondary"):
        bucket = rate_limits.get(key)
        if isinstance(bucket, dict) and "usedPercent" in bucket:
            win = bucket.get("windowDurationMins")
            item: dict[str, Any] = {
                "label": quota_label_for_window(win if isinstance(win, int) else None),
                "used_percent": float(bucket["usedPercent"]),
            }
            if isinstance(win, int) and win > 0:
                item["window_mins"] = win
            resets = bucket.get("resetsAt")
            if isinstance(resets, (int, float)) and resets > 0:
                item["resets_at"] = float(resets)
            out.append(item)
    for key, label, win in (
        ("five_hour", "5h window", 300),
        ("seven_day", "7d window", 10080),
        ("seven_day_sonnet", "7d Sonnet", 10080),
        ("seven_day_opus", "7d Opus", 10080),
    ):
        bucket = rate_limits.get(key)
        if isinstance(bucket, dict) and "used_percentage" in bucket:
            item = {
                "label": label,
                "window_mins": win,
                "used_percent": float(bucket["used_percentage"]),
            }
            resets = bucket.get("resets_at")
            if isinstance(resets, (int, float)) and resets > 0:
                item["resets_at"] = float(resets)
            out.append(item)
    return out


def command_model_and_effort(argv: list[str] | tuple[str, ...] | None) -> tuple[str, str]:
    model = ""
    effort = ""
    if not isinstance(argv, (list, tuple)):
        return model, effort
    for i in range(len(argv) - 1):
        flag = str(argv[i])
        val = str(argv[i + 1])
        if flag in ("--model", "-m") and val and not val.startswith("-"):
            model = val[:100]
        elif flag == "--effort" and val and not val.startswith("-"):
            effort = val[:40]
    return model, effort


_AUTH_MARKERS = (
    "oauth_not_allowed_for_organization",
    "oauth session expired",
    "not logged in",
    "please run /login",
    "authentication_error",
    "authentication expired",
    "run agy login",
    "sign in required",
    "invalid api key",
    "401 unauthorized",
)
_RATE_MARKERS = (
    "rate_limit",
    "rate limit",
    "quota exceeded",
    "too many requests",
    "usage limit",
    "429",
)
_TIMEOUT_MARKERS = ("print_timeout", "timed out", "deadline exceeded")
_TRANSIENT_MARKERS = (
    "connection reset",
    "connection refused",
    "econnreset",
    "temporary failure",
    "502 bad gateway",
    "503 service unavailable",
    "504 gateway timeout",
    "overloaded",
)


def classify_subprocess_failure(
    driver_name: str,
    returncode: int,
    stdout: str,
    stderr: str,
) -> DriverError:
    combined = ((stdout or "") + "\n" + (stderr or "")).lower()
    if any(m in combined for m in _AUTH_MARKERS):
        return DriverError(
            "auth_required",
            f"{driver_name}_auth_required",
            f"{driver_name} authentication expired or required",
        )
    if any(m in combined for m in _RATE_MARKERS):
        return DriverError(
            "rate_limited",
            f"{driver_name}_rate_limited",
            f"{driver_name} rate limit or quota reached",
            retry_after=time.time() + 300.0,
        )
    if any(m in combined for m in _TIMEOUT_MARKERS):
        return DriverError(
            "timeout",
            f"{driver_name}_timeout",
            "Adapter timed out",
            preserve_session=True,
        )
    if any(m in combined for m in _TRANSIENT_MARKERS):
        return DriverError(
            "transient",
            f"{driver_name}_transient",
            f"{driver_name} transient upstream error",
        )
    return DriverError(
        "internal",
        f"{driver_name}_exit_{returncode}",
        f"Adapter exited with status {returncode}",
    )


def strip_hub_env(env: dict[str, str] | None = None) -> dict[str, str]:
    src = os.environ if env is None else env
    return {
        k: v
        for k, v in src.items()
        if not k.startswith("AGENT_HUB_") and not k.startswith("AGENT_BUS_")
    }


def run_subprocess_cancellable(
    argv: list[str],
    stdin_text: str,
    timeout_sec: float,
    *,
    cwd: Path | str | None = None,
    cancel_event: threading.Event | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str, float]:
    """Run subprocess in a new process group with prompt on stdin and stripped Hub env."""
    child_env = strip_hub_env(env)
    started = time.monotonic()
    if cwd is not None:
        cwd_path = Path(cwd)
        cwd_path.mkdir(parents=True, mode=0o700, exist_ok=True)
        workdir_ctx: Any = contextlib.nullcontext(str(cwd_path))
    else:
        workdir_ctx = tempfile.TemporaryDirectory()

    with workdir_ctx as workdir:
        try:
            proc = subprocess.Popen(
                argv,
                cwd=workdir,
                env=child_env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
        except FileNotFoundError as exc:
            raise DriverError(
                "internal",
                "binary_not_found",
                "Configured driver binary not found",
                pre_execution=True,
            ) from exc
        except OSError as exc:
            raise DriverError(
                "internal",
                "spawn_failed",
                f"Failed to start adapter process ({type(exc).__name__})",
                pre_execution=True,
            ) from exc

        try:
            if cancel_event is None:
                try:
                    out, err = proc.communicate(stdin_text, timeout=timeout_sec)
                except subprocess.TimeoutExpired as exc:
                    with contextlib.suppress(OSError):
                        os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                    raise DriverError(
                        "timeout",
                        "subprocess_timeout",
                        "Adapter timed out",
                        preserve_session=True,
                    ) from exc
            else:
                out_chunks: list[str] = []
                err_chunks: list[str] = []

                def _feed_stdin() -> None:
                    try:
                        if proc.stdin is not None:
                            if stdin_text:
                                proc.stdin.write(stdin_text)
                            proc.stdin.close()
                    except OSError:
                        pass

                def _drain(stream: Any, sink: list[str]) -> None:
                    try:
                        if stream is not None:
                            sink.append(stream.read())
                    except OSError:
                        pass

                t_in = threading.Thread(target=_feed_stdin, daemon=True)
                t_out = threading.Thread(target=_drain, args=(proc.stdout, out_chunks), daemon=True)
                t_err = threading.Thread(target=_drain, args=(proc.stderr, err_chunks), daemon=True)
                t_in.start()
                t_out.start()
                t_err.start()
                deadline = time.monotonic() + timeout_sec
                while proc.poll() is None:
                    if cancel_event.is_set():
                        with contextlib.suppress(OSError):
                            os.killpg(proc.pid, signal.SIGTERM)
                        try:
                            proc.wait(timeout=2.0)
                        except subprocess.TimeoutExpired:
                            with contextlib.suppress(OSError):
                                os.killpg(proc.pid, signal.SIGKILL)
                            proc.wait()
                        raise ExecutionCancelledError("Workspace access revoked or job cancelled")
                    if time.monotonic() >= deadline:
                        with contextlib.suppress(OSError):
                            os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait()
                        raise DriverError(
                            "timeout",
                            "subprocess_timeout",
                            "Adapter timed out",
                            preserve_session=True,
                        )
                    cancel_event.wait(0.1)
                t_out.join(timeout=2.0)
                t_err.join(timeout=2.0)
                out = "".join(out_chunks)
                err = "".join(err_chunks)
        except BaseException:
            if proc.poll() is None:
                with contextlib.suppress(OSError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            raise
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    with contextlib.suppress(OSError):
                        stream.close()

    return proc.returncode, out, err, round(time.monotonic() - started, 2)


def replace_flag_value(argv: list[str], flags: tuple[str, ...], value: str) -> tuple[list[str], bool]:
    out = list(argv)
    for i in range(len(out) - 1):
        if out[i] in flags:
            out[i + 1] = value
            return out, True
    return out, False


class AgentDriver:
    """Interface implemented by all pluggable CLI worker drivers."""

    name: str = "base"

    def __init__(self, command: list[str] | None = None, *, base_dir: Path | None = None) -> None:
        self.command = list(command or [])
        self.base_dir = base_dir

    def format_stdin(self, prompt: str) -> str:
        return prompt

    def workspace_prompt_instructions(self, workspace: WorkspaceSpec | None) -> str:
        return ""

    def build_command(self, req: DriverTurnRequest) -> tuple[list[str], str | None]:
        raise NotImplementedError

    def parse_output(self, raw_stdout: str, *, fallback_session_id: str | None = None) -> DriverTurnResult:
        raise NotImplementedError

    def run_turn(self, req: DriverTurnRequest) -> DriverTurnResult:
        argv, fallback_sid = self.build_command(req)
        stdin_text = self.format_stdin(req.prompt)
        rc, out, err, dur = run_subprocess_cancellable(
            argv,
            stdin_text,
            float(req.timeout_sec),
            cwd=req.cwd,
            cancel_event=req.cancel_event,
        )
        if rc != 0:
            raise classify_subprocess_failure(self.name, rc, out, err)
        res = self.parse_output(out, fallback_session_id=fallback_sid)
        if res.duration_sec is None:
            res.duration_sec = dur
        return res

    def collect_telemetry(self) -> dict[str, Any] | None:
        return None

    def health_check(self) -> dict[str, Any]:
        binary = self.command[0] if self.command else ""
        exists = bool(binary and os.path.isfile(binary) and os.access(binary, os.X_OK))
        return {"driver": self.name, "binary": binary, "executable": exists}


def sanitize_public_error(exc: BaseException) -> str:
    """Map exceptions to closed-set, secret-free descriptions suitable for VPS logs."""
    if isinstance(exc, DriverError):
        return exc.public_message
    if isinstance(exc, subprocess.TimeoutExpired):
        return "Adapter timed out"
    if isinstance(exc, ValueError):
        return "Local adapter configuration error"
    return "Local adapter failed"


_RESETS_NUM_RE = re.compile(r"retry\s+after\s+(\d+(?:\.\d+)?)\s*s", re.IGNORECASE)


def extract_retry_after_hint(text: str, default_sec: float = 300.0) -> float:
    m = _RESETS_NUM_RE.search(text or "")
    if m:
        return time.time() + max(5.0, min(86400.0, float(m.group(1))))
    return time.time() + default_sec
