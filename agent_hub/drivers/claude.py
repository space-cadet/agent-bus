"""Claude Code CLI driver and telemetry collector."""

from __future__ import annotations

import contextlib
import json
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from agent_hub.drivers.base import (
    AgentDriver,
    DriverError,
    DriverTurnRequest,
    DriverTurnResult,
    extract_retry_after_hint,
    parse_rate_limits_dict,
    replace_flag_value,
)


def extract_claude_json_with_meta(raw: str) -> tuple[str, dict[str, Any]]:
    meta: dict[str, Any] = {}
    text = (raw or "").strip()
    saw_json = False
    last_result: dict[str, Any] | None = None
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
        t = evt.get("type")
        if t == "system" and evt.get("subtype") == "init":
            saw_json = True
            if isinstance(evt.get("model"), str) and evt["model"]:
                meta["model"] = evt["model"]
        elif t == "rate_limit_event":
            saw_json = True
            info = evt.get("rate_limit_info") or evt.get("rate_limits")
            if isinstance(info, dict):
                meta["rate_limits"] = info
        elif t == "result":
            saw_json = True
            last_result = evt
            if isinstance(evt.get("result"), str):
                text = evt["result"].strip()
            if isinstance(evt.get("duration_ms"), (int, float)):
                meta["duration_sec"] = round(float(evt["duration_ms"]) / 1000.0, 2)
            usage = evt.get("usage")
            if isinstance(usage, dict):
                u: dict[str, Any] = {}
                for src, dst in (
                    ("input_tokens", "input_tokens"),
                    ("output_tokens", "output_tokens"),
                    ("cache_read_input_tokens", "cache_read_tokens"),
                    ("cache_creation_input_tokens", "cache_creation_tokens"),
                ):
                    v = usage.get(src)
                    if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
                        u[dst] = int(v)
                think = (usage.get("output_tokens_details") or {}).get("thinking_tokens")
                if isinstance(think, (int, float)) and not isinstance(think, bool) and think >= 0:
                    u["thinking_tokens"] = int(think)
                if "input_tokens" in u or "output_tokens" in u:
                    u["total_tokens"] = u.get("input_tokens", 0) + u.get("output_tokens", 0)
                cost = evt.get("total_cost_usd")
                if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost >= 0:
                    u["cost_usd"] = round(float(cost), 6)
                if u:
                    meta["usage"] = u
            mu = evt.get("modelUsage")
            if isinstance(mu, dict) and mu and "model" not in meta:
                meta["model"] = next(iter(mu.keys()))
            if evt.get("is_error"):
                code = str(evt.get("api_error_code") or evt.get("api_error_type") or "")
                res_text = str(evt.get("result") or "")
                if code:
                    meta["api_error_code"] = code[:80]
                if code == "oauth_not_allowed_for_organization" or "oauth_not_allowed" in res_text.lower():
                    raise DriverError(
                        "auth_required",
                        "oauth_not_allowed_for_organization",
                        "Claude authentication expired or disallowed",
                    )
                if "rate" in code.lower() or "429" in code or "limit" in res_text.lower():
                    retry_at: float | None = None
                    rl = meta.get("rate_limits")
                    if isinstance(rl, dict):
                        for bucket_key in ("five_hour", "seven_day"):
                            b = rl.get(bucket_key)
                            if isinstance(b, dict) and isinstance(b.get("resets_at"), (int, float)):
                                retry_at = float(b["resets_at"])
                                break
                    raise DriverError(
                        "rate_limited",
                        code or "claude_rate_limited",
                        "Claude rate limit or quota reached",
                        retry_after=retry_at or extract_retry_after_hint(res_text),
                    )
                raise DriverError(
                    "internal",
                    code[:60] or "claude_error",
                    f"Claude adapter failed ({code or 'error'})",
                )
    if not saw_json:
        return (raw or "").strip(), meta
    if last_result is not None and not text:
        raise DriverError("internal", "claude_empty_reply", "Adapter returned an empty reply")
    return text, meta


def collect_claude_telemetry(
    claude_bin: str,
    base_dir: Path | str | None = None,
    claude_home: Path | str | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    now = time.time()
    c_home = Path(claude_home) if claude_home else Path.home() / ".claude"
    hub_base = Path(base_dir) if base_dir else Path.home() / ".agent-hub"
    out: dict[str, Any] = {"updated_at": now}

    cat_dir = c_home / "cache" / "model-catalog"
    best_cat: dict[str, Any] | None = None
    best_ts = -1.0
    if cat_dir.is_dir():
        for f in sorted(cat_dir.glob("*-cc.json")):
            with contextlib.suppress(OSError, ValueError):
                d = json.loads(f.read_text(encoding="utf-8"))
                ts = float(d.get("fetchedAt") or 0) / 1000.0 if isinstance(d, dict) else 0.0
                if ts <= 0:
                    ts = f.stat().st_mtime
                if ts >= best_ts and isinstance(d, dict) and isinstance(d.get("catalog"), dict):
                    best_ts = ts
                    best_cat = d["catalog"]
    if best_cat:
        models_raw = (best_cat.get("config") or {}).get("models") or []
        models: list[str] = []
        for item in models_raw:
            if isinstance(item, dict):
                mid = item.get("id") or item.get("value") or item.get("model")
                if isinstance(mid, str) and mid:
                    models.append(mid)
            elif isinstance(item, str) and item:
                models.append(item)
        if models:
            out["models"] = models[:40]
            out["models_source"] = "claude_cache"
            out["models_updated_at"] = best_ts if best_ts > 0 else now
        state_model = (best_cat.get("state") or {}).get("model")
        if isinstance(state_model, str) and state_model:
            out["default_model"] = state_model

    # Prefer v3 base_dir telemetry hook file; fall back to legacy ~/.agent-bus during cutover.
    sl_candidates = [hub_base / "telemetry" / "claude.json", Path.home() / ".agent-bus" / "telemetry" / "claude.json"]
    for sl_path in sl_candidates:
        if not sl_path.is_file():
            continue
        with contextlib.suppress(OSError, ValueError):
            sl_data = json.loads(sl_path.read_text(encoding="utf-8"))
            if isinstance(sl_data, dict):
                quotas = parse_rate_limits_dict(sl_data.get("rate_limits"))
                if quotas:
                    out["quotas"] = quotas
                    out["quota_source"] = "claude_statusline"
                    out["quota_updated_at"] = sl_path.stat().st_mtime
                model_obj = sl_data.get("model")
                if isinstance(model_obj, dict) and isinstance(model_obj.get("display_name"), str):
                    out.setdefault("default_model", model_obj["display_name"])
                break

    stats_path = c_home / "stats-cache.json"
    if stats_path.is_file():
        with contextlib.suppress(OSError, ValueError):
            st = json.loads(stats_path.read_text(encoding="utf-8"))
            if isinstance(st, dict):
                mu = st.get("modelUsage") or {}
                total_tok = 0
                if isinstance(mu, dict):
                    for vals in mu.values():
                        if isinstance(vals, dict):
                            total_tok += int(vals.get("inputTokens") or 0) + int(vals.get("outputTokens") or 0)
                us: dict[str, Any] = {
                    "source": "claude_stats_cache",
                    "note": "Local cumulative stats (not live quota %)",
                    "updated_at": stats_path.stat().st_mtime,
                }
                if total_tok > 0:
                    us["total_tokens"] = total_tok
                if isinstance(st.get("totalSessions"), int):
                    us["total_sessions"] = st["totalSessions"]
                if isinstance(st.get("totalMessages"), int):
                    us["total_messages"] = st["totalMessages"]
                if isinstance(st.get("lastComputedDate"), str) and st["lastComputedDate"]:
                    us["last_computed_date"] = st["lastComputedDate"]
                out["usage_summary"] = us

    if claude_bin:
        with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError):
            p = subprocess.run(
                [claude_bin, "auth", "status"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            if p.stdout.strip().startswith("{"):
                ad = json.loads(p.stdout)
                if isinstance(ad, dict):
                    plan = ad.get("planTier") or ad.get("subscriptionType")
                    if isinstance(plan, str) and plan:
                        out["plan"] = plan
                    if ad.get("loggedIn") is False:
                        out["probe_error"] = "Claude CLI not signed in"
                    else:
                        out["probe_error"] = ""
    return out


class ClaudeDriver(AgentDriver):
    name = "claude"

    def build_command(self, req: DriverTurnRequest) -> tuple[list[str], str | None]:
        argv = [arg for arg in self.command if arg != "--no-session-persistence"]
        ws = req.workspace
        ws_path = ws.path if ws and ws.mode in ("read_only", "read_write") else None
        is_rw = bool(ws and ws.mode == "read_write")
        if ws_path:
            tools_val = "Read,Glob,Grep,Edit,Write" if is_rw else "Read,Glob,Grep"
            argv, replaced = replace_flag_value(argv, ("--tools",), tools_val)
            if not replaced:
                argv.extend(["--tools", tools_val])
            if is_rw and "--permission-mode" not in argv:
                argv.extend(["--permission-mode", "acceptEdits"])
            if "--add-dir" not in argv:
                argv.extend(["--add-dir", ws_path])
        if req.session and req.session.session_id:
            sid = req.session.session_id
            return argv + ["--resume", sid], sid
        sid = str(uuid.uuid4())
        return argv + ["--session-id", sid], sid

    def parse_output(self, raw_stdout: str, *, fallback_session_id: str | None = None) -> DriverTurnResult:
        text, meta = extract_claude_json_with_meta(raw_stdout)
        if not text:
            raise DriverError("internal", "claude_empty_reply", "Adapter returned an empty reply")
        return DriverTurnResult(
            text=text,
            session_id=fallback_session_id,
            model=str(meta.get("model") or ""),
            duration_sec=meta.get("duration_sec"),
            usage=meta.get("usage"),
            rate_limits=meta.get("rate_limits"),
        )

    def collect_telemetry(self) -> dict[str, Any] | None:
        return collect_claude_telemetry(self.command[0] if self.command else "", base_dir=self.base_dir)
