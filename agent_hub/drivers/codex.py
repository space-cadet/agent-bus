"""Codex CLI driver and app-server telemetry collector."""

from __future__ import annotations

import contextlib
import json
import re
import select
import subprocess
import time
from pathlib import Path
from typing import Any

from agent_hub.drivers.base import (
    AgentDriver,
    DriverError,
    DriverTurnRequest,
    DriverTurnResult,
    WorkspaceSpec,
    classify_subprocess_failure,
    parse_rate_limits_dict,
    replace_flag_value,
)


def _parse_codex_usage(raw_usage: Any) -> dict[str, int] | None:
    if not isinstance(raw_usage, dict):
        return None
    out: dict[str, int] = {}
    inp = raw_usage.get("input_tokens")
    outp = raw_usage.get("output_tokens")
    cached = raw_usage.get("cached_input_tokens")
    if isinstance(inp, (int, float)) and not isinstance(inp, bool):
        out["input_tokens"] = int(inp)
    if isinstance(outp, (int, float)) and not isinstance(outp, bool):
        out["output_tokens"] = int(outp)
    if isinstance(cached, (int, float)) and not isinstance(cached, bool):
        out["cache_read_tokens"] = int(cached)
    if "input_tokens" in out or "output_tokens" in out:
        out["total_tokens"] = out.get("input_tokens", 0) + out.get("output_tokens", 0)
    return out or None


def extract_codex_json_with_meta(raw: str) -> tuple[str, str | None, dict[str, Any]]:
    thread_id: str | None = None
    last_text: str | None = None
    saw_event = False
    meta: dict[str, Any] = {}
    error_blob = ""
    for line in (raw or "").splitlines():
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            evt = json.loads(stripped)
        except ValueError:
            continue
        if not isinstance(evt, dict) or "type" not in evt:
            continue
        saw_event = True
        etype = evt["type"]
        if etype == "thread.started" and isinstance(evt.get("thread_id"), str):
            thread_id = evt["thread_id"]
        elif etype == "turn.completed":
            usage = _parse_codex_usage(evt.get("usage"))
            if usage:
                meta["usage"] = usage
        elif etype in ("error", "turn.failed"):
            err_val = evt.get("error") or evt.get("message") or ""
            if isinstance(err_val, dict):
                error_blob = str(err_val.get("message") or err_val.get("code") or "")
            else:
                error_blob = str(err_val)
        elif etype == "item.completed":
            item = evt.get("item")
            if (
                isinstance(item, dict)
                and item.get("type") == "agent_message"
                and isinstance(item.get("text"), str)
            ):
                last_text = item["text"]
    if not saw_event:
        return (raw or "").strip(), None, meta
    cleaned = (last_text or "").strip()
    if error_blob and not cleaned:
        raise classify_subprocess_failure("codex", 1, error_blob, "")
    return cleaned, thread_id, meta


def _read_codex_fallback_models(codex_home: Path | str | None = None) -> tuple[list[str], str, float | None]:
    base = Path(codex_home) if codex_home else Path.home() / ".codex"
    models: list[str] = []
    default_model = ""
    fetched_at: float | None = None
    cfg_path = base / "config.toml"
    if cfg_path.is_file():
        with contextlib.suppress(OSError):
            for line in cfg_path.read_text(encoding="utf-8", errors="replace").splitlines():
                m = re.match(r'^\s*model\s*=\s*"([^"]+)"', line)
                if m:
                    default_model = m.group(1)
                    break
    cache_path = base / "models_cache.json"
    if cache_path.is_file():
        with contextlib.suppress(OSError, ValueError):
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("models"), list):
                for item in data["models"][:40]:
                    if isinstance(item, dict):
                        slug = item.get("slug") or item.get("id")
                        if isinstance(slug, str) and slug:
                            models.append(slug)
                fetched_at = cache_path.stat().st_mtime
    return models, default_model, fetched_at


def collect_codex_telemetry(
    codex_bin: str,
    codex_home: Path | str | None = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    now = time.time()
    out: dict[str, Any] = {"updated_at": now}
    errors: list[str] = []
    fallback_models, default_model, fallback_ts = _read_codex_fallback_models(codex_home)
    if default_model:
        out["default_model"] = default_model

    proc: subprocess.Popen[str] | None = None
    try:
        proc = subprocess.Popen(
            [codex_bin, "-s", "read-only", "-a", "never", "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )

        def send(obj: dict[str, Any]) -> None:
            assert proc is not None and proc.stdin is not None
            proc.stdin.write(json.dumps(obj) + "\n")
            proc.stdin.flush()

        def recv_id(target_id: int, deadline: float) -> dict[str, Any] | None:
            assert proc is not None and proc.stdout is not None
            while time.time() < deadline:
                wait = max(0.05, min(0.5, deadline - time.time()))
                ready, _, _ = select.select([proc.stdout], [], [], wait)
                if not ready:
                    continue
                line = proc.stdout.readline()
                if not line:
                    return None
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("id") == target_id:
                    return msg
            return None

        deadline = time.time() + timeout
        send(
            {
                "id": 1,
                "method": "initialize",
                "params": {"clientInfo": {"name": "agent-hub-telemetry", "version": "3.0"}},
            }
        )
        if recv_id(1, deadline) is None:
            raise TimeoutError("codex app-server initialize timed out")
        send({"method": "initialized"})

        send({"id": 2, "method": "model/list", "params": {}})
        m_res = recv_id(2, deadline)
        if isinstance(m_res, dict) and isinstance(m_res.get("result"), dict):
            rows = m_res["result"].get("data") or m_res["result"].get("models") or []
            ids = [
                str(row.get("id") or row.get("model") or row.get("slug"))
                for row in rows
                if isinstance(row, dict) and (row.get("id") or row.get("model") or row.get("slug"))
            ]
            if ids:
                out["models"] = ids[:40]
                out["models_source"] = "codex_app_server"
                out["models_updated_at"] = now

        send({"id": 3, "method": "account/rateLimits/read", "params": {}})
        rl_res = recv_id(3, deadline)
        if rl_res is None:
            errors.append("codex rateLimits timed out")
        elif isinstance(rl_res, dict) and isinstance(rl_res.get("result"), dict):
            res = rl_res["result"]
            rl = res.get("rateLimits") if isinstance(res.get("rateLimits"), dict) else {}
            quotas = parse_rate_limits_dict(rl)
            if quotas:
                out["quotas"] = quotas
            if isinstance(rl.get("planType"), str) and rl["planType"]:
                out["plan"] = rl["planType"]
            if isinstance(res.get("ordinaryUsageAllowed"), bool):
                out["ordinary_usage_allowed"] = res["ordinaryUsageAllowed"]
            credits = rl.get("credits")
            if isinstance(credits, dict) and credits.get("balance") is not None:
                out["credits_balance"] = str(credits["balance"])
            out["quota_source"] = "codex_app_server"
            out["quota_updated_at"] = now

        send({"id": 4, "method": "account/usage/read", "params": {}})
        u_res = recv_id(4, deadline)
        if isinstance(u_res, dict) and isinstance(u_res.get("result"), dict):
            summ = u_res["result"].get("summary")
            if isinstance(summ, dict):
                us: dict[str, Any] = {"source": "codex_app_server", "updated_at": now}
                for src, dst in (
                    ("lifetimeTokens", "lifetime_tokens"),
                    ("peakDailyTokens", "peak_daily_tokens"),
                    ("currentStreakDays", "streak_days"),
                ):
                    v = summ.get(src)
                    if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
                        us[dst] = int(v)
                if len(us) > 2:
                    out["usage_summary"] = us
    except (OSError, subprocess.SubprocessError, TimeoutError, ValueError) as exc:
        errors.append(f"codex probe failed: {type(exc).__name__}")
    finally:
        if proc is not None:
            with contextlib.suppress(OSError):
                proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    proc.kill()

    if "models" not in out and fallback_models:
        out["models"] = fallback_models[:40]
        out["models_source"] = "codex_cache"
        out["models_updated_at"] = fallback_ts or now
    if errors and "quotas" not in out:
        out["probe_error"] = "; ".join(errors)[:160]
    elif not errors:
        out["probe_error"] = ""
    return out


class CodexDriver(AgentDriver):
    name = "codex"

    def workspace_prompt_instructions(self, workspace: WorkspaceSpec | None) -> str:
        return ""

    def build_command(self, req: DriverTurnRequest) -> tuple[list[str], str | None]:
        argv = [arg for arg in self.command if arg != "--ephemeral"]
        if argv and argv[-1] == "-":
            argv = argv[:-1]
        ws = req.workspace
        ws_path = ws.path if ws and ws.mode in ("read_only", "read_write") else None
        is_rw = bool(ws and ws.mode == "read_write")
        if ws_path:
            sandbox_val = "workspace-write" if is_rw else "read-only"
            argv, replaced = replace_flag_value(argv, ("--sandbox", "-s"), sandbox_val)
            if not replaced and is_rw:
                argv.extend(["--sandbox", sandbox_val])
        if req.session and req.session.session_id:
            sid = req.session.session_id
            return argv + ["resume", "--json", sid, "-"], sid
        if ws_path and "-C" not in argv and "--cd" not in argv:
            argv = argv + ["-C", ws_path]
        return argv + ["--json", "-"], None

    def parse_output(self, raw_stdout: str, *, fallback_session_id: str | None = None) -> DriverTurnResult:
        text, thread_id, meta = extract_codex_json_with_meta(raw_stdout)
        if not text:
            raise DriverError("internal", "codex_empty_reply", "Adapter returned an empty reply")
        return DriverTurnResult(
            text=text,
            session_id=thread_id or fallback_session_id,
            usage=meta.get("usage"),
        )

    def collect_telemetry(self) -> dict[str, Any] | None:
        if not self.command:
            return None
        return collect_codex_telemetry(self.command[0])
