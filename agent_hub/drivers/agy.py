"""Antigravity CLI (agy) driver and telemetry collector."""

from __future__ import annotations

import json
import re
import subprocess
import time
from typing import Any

from agent_hub.drivers.base import (
    AgentDriver,
    DriverError,
    DriverTurnRequest,
    DriverTurnResult,
    WorkspaceSpec,
    extract_retry_after_hint,
    parse_iso_or_epoch,
    replace_flag_value,
)


def format_agy_input(prompt: str) -> str:
    return (
        json.dumps(
            {"event": "user", "message": {"role": "user", "content": prompt}},
            ensure_ascii=False,
        )
        + "\n"
    )


def extract_agy_json_with_meta(raw: str) -> tuple[str, str | None, dict[str, Any]]:
    conversation_id: str | None = None
    last_text: str | None = None
    saw_event = False
    denied_tool: str | None = None
    finished_reason: str | None = None
    meta: dict[str, Any] = {}
    for line in (raw or "").splitlines():
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            evt = json.loads(stripped)
        except ValueError:
            continue
        if not isinstance(evt, dict) or "event" not in evt:
            continue
        saw_event = True
        if isinstance(evt.get("conversation_id"), str):
            conversation_id = evt["conversation_id"]
        if isinstance(evt.get("model"), str) and evt["model"]:
            meta["model"] = evt["model"]
        if evt["event"] == "step_update":
            su = evt.get("step_update")
            if isinstance(su, dict):
                st = str(su.get("state", "")).upper()
                tool_name = su.get("tool_name")
                tool_info = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
                err_blob = " ".join(
                    str(v)
                    for v in (
                        su.get("error", ""),
                        tool_info.get("error", ""),
                        tool_info.get("output", ""),
                    )
                    if v
                ).lower()
                if st in ("DENIED", "REJECTED", "FAILED", "ERROR", "CANCELLED") or (
                    "permission" in err_blob and ("denied" in err_blob or "rejected" in err_blob)
                ):
                    denied_tool = str(tool_name or tool_info.get("name") or denied_tool or "tool")
        if evt["event"] == "result":
            res = evt.get("result")
            if isinstance(res, dict):
                if isinstance(res.get("conversation_id"), str):
                    conversation_id = res["conversation_id"]
                if isinstance(res.get("model"), str) and res["model"]:
                    meta["model"] = res["model"]
                if isinstance(res.get("duration_seconds"), (int, float)):
                    meta["duration_sec"] = round(float(res["duration_seconds"]), 2)
                raw_usage = res.get("usage")
                if isinstance(raw_usage, dict):
                    u: dict[str, int] = {}
                    for k in (
                        "input_tokens",
                        "output_tokens",
                        "thinking_tokens",
                        "cache_read_tokens",
                        "total_tokens",
                    ):
                        v = raw_usage.get(k)
                        if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
                            u[k] = int(v)
                    if u:
                        meta["usage"] = u
                status = res.get("status")
                reason = res.get("finished_reason")
                if reason:
                    finished_reason = str(reason)
                if status == "ERROR" or reason == "print_timeout":
                    err_str = str(res.get("error") or reason or "error")
                    low = err_str.lower()
                    if reason == "print_timeout" or "print_timeout" in low or "timed out" in low:
                        raise DriverError(
                            "timeout",
                            "print_timeout",
                            "Adapter timed out",
                            preserve_session=bool(conversation_id),
                        )
                    if any(m in low for m in ("sign in", "not logged in", "authentication", "oauth")):
                        raise DriverError(
                            "auth_required",
                            "agy_auth_required",
                            "Antigravity authentication required",
                        )
                    if any(m in low for m in ("quota", "rate limit", "429", "resource exhausted")):
                        raise DriverError(
                            "rate_limited",
                            "agy_rate_limited",
                            "Antigravity rate limit or quota reached",
                            retry_after=extract_retry_after_hint(err_str),
                        )
                    raise DriverError("internal", "agy_error", "Headless Antigravity adapter failed")
                if isinstance(res.get("response"), str):
                    last_text = res["response"]
    if not saw_event:
        return (raw or "").strip(), None, meta
    cleaned = (last_text or "").strip()
    if not cleaned:
        if denied_tool:
            raise DriverError("internal", "tool_permission_denied", "Headless tool permission denied")
        if finished_reason:
            raise DriverError("internal", "agy_empty_reply", f"Adapter returned an empty reply ({finished_reason})")
        raise DriverError("internal", "agy_empty_reply", "Adapter returned an empty reply")
    return cleaned, conversation_id, meta


def _parse_agy_models_output(text: str) -> list[str]:
    models: list[str] = []
    seen: set[str] = set()
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s.lower().startswith(("fetching", "available", "error:", "usage:", "model", "---", "note:")):
            continue
        s = re.sub(r"^[-*•]\s+", "", s)
        token = s.split()[0].strip(",:")
        if token and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{1,80}", token) and token not in seen:
            seen.add(token)
            models.append(token)
    return models[:40]


def _parse_agy_usage_json(data: Any) -> tuple[list[dict[str, Any]], str]:
    if not isinstance(data, dict):
        return [], ""
    quotas: list[dict[str, Any]] = []
    plan = ""
    for pk in ("plan", "plan_name", "tier", "subscription"):
        if isinstance(data.get(pk), str) and data[pk]:
            plan = data[pk][:40]
            break

    groups = ((data.get("command") or {}).get("data") or {}).get("groups")
    if isinstance(groups, list):
        for group in groups:
            if not isinstance(group, dict):
                continue
            gname = str(group.get("name") or "").strip()
            short_group = (
                "Gemini"
                if "gemini" in gname.lower()
                else "Claude/GPT"
                if ("claude" in gname.lower() or "gpt" in gname.lower())
                else gname[:24]
            )
            for b in group.get("buckets") or []:
                if not isinstance(b, dict):
                    continue
                win = str(b.get("window") or "").strip().lower()
                win_label = "7d" if win == "weekly" else ("5h" if win == "5h" else (win or b.get("name") or "Quota"))
                win_mins = 10080 if win == "weekly" else (300 if win == "5h" else None)
                label = f"{short_group} · {win_label}" if short_group else str(win_label)
                pct: float | None = None
                if isinstance(b.get("remaining_fraction"), (int, float)) and not isinstance(b.get("remaining_fraction"), bool):
                    pct = (1.0 - float(b["remaining_fraction"])) * 100.0
                elif isinstance(b.get("used_percent"), (int, float)):
                    pct = float(b["used_percent"])
                elif isinstance(b.get("used_percentage"), (int, float)):
                    pct = float(b["used_percentage"])
                item: dict[str, Any] = {"label": label[:60]}
                if win_mins is not None:
                    item["window_mins"] = win_mins
                if pct is not None:
                    item["used_percent"] = round(max(0.0, min(100.0, pct)), 1)
                resets = parse_iso_or_epoch(b.get("reset_time") or b.get("resets_at"))
                if resets is not None and resets > 0:
                    item["resets_at"] = resets
                if len(item) > 1:
                    quotas.append(item)
        if quotas:
            return quotas[:10], plan

    for arr_key in ("quotas", "limits", "buckets", "windows", "models"):
        arr = data.get(arr_key)
        if not isinstance(arr, list):
            continue
        for row in arr[:10]:
            if not isinstance(row, dict):
                continue
            label = str(row.get("label") or row.get("name") or row.get("model") or row.get("id") or "Quota")
            pct = row.get("used_percent")
            if pct is None:
                pct = row.get("used_percentage")
            if pct is None and isinstance(row.get("used"), (int, float)) and isinstance(row.get("limit"), (int, float)) and row["limit"] > 0:
                pct = (float(row["used"]) / float(row["limit"])) * 100.0
            if pct is None and isinstance(row.get("remaining_fraction"), (int, float)):
                pct = (1.0 - float(row["remaining_fraction"])) * 100.0
            if pct is None and isinstance(row.get("remaining_percent"), (int, float)):
                pct = 100.0 - float(row["remaining_percent"])
            item = {"label": label[:60]}
            if isinstance(pct, (int, float)) and not isinstance(pct, bool):
                item["used_percent"] = round(float(pct), 1)
            resets = parse_iso_or_epoch(row.get("resets_at") or row.get("reset_time"))
            if resets is not None and resets > 0:
                item["resets_at"] = resets
            if isinstance(row.get("remaining"), str):
                item["remaining"] = row["remaining"][:60]
            if len(item) > 1:
                quotas.append(item)
    return quotas[:10], plan


def collect_agy_telemetry(agy_bin: str, timeout: float = 35.0) -> dict[str, Any]:
    now = time.time()
    out: dict[str, Any] = {"updated_at": now}
    errors: list[str] = []

    try:
        pm = subprocess.run(
            [agy_bin, "models"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        combined = (pm.stdout + "\n" + pm.stderr).strip()
        if pm.returncode == 0:
            models = _parse_agy_models_output(pm.stdout)
            if models:
                out["models"] = models
                out["models_source"] = "agy_cli"
                out["models_updated_at"] = now
        elif "sign in" in combined.lower() or "authentication" in combined.lower():
            errors.append("agy CLI not signed in (run agy login)")
        else:
            errors.append(f"agy models exited {pm.returncode}")
    except (OSError, subprocess.SubprocessError):
        errors.append("agy models timed out or failed")

    if not any("not signed in" in e for e in errors):
        try:
            pu = subprocess.run(
                [agy_bin, "usage", "--json"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            combined = (pu.stdout + "\n" + pu.stderr).strip()
            if pu.returncode == 0 and pu.stdout.strip().startswith("{"):
                quotas, plan = _parse_agy_usage_json(json.loads(pu.stdout))
                if quotas:
                    out["quotas"] = quotas
                if plan:
                    out["plan"] = plan
                out["quota_source"] = "agy_usage"
                out["quota_updated_at"] = now
            elif "sign in" in combined.lower() or "authentication" in combined.lower():
                errors.append("agy CLI not signed in (run agy login)")
            else:
                errors.append(f"agy usage exited {pu.returncode}")
        except (OSError, subprocess.SubprocessError, ValueError):
            errors.append("agy usage timed out or failed")

    if errors:
        out["probe_error"] = "; ".join(dict.fromkeys(errors))[:160]
    else:
        out["probe_error"] = ""
    return out


class AgyDriver(AgentDriver):
    name = "agy"

    def format_stdin(self, prompt: str) -> str:
        return format_agy_input(prompt)

    def workspace_prompt_instructions(self, workspace: WorkspaceSpec | None) -> str:
        if not workspace:
            return ""
        if workspace.mode == "read_write":
            return (
                "IMPORTANT (headless Antigravity sandbox): Use ONLY the built-in file tools "
                f"(`read_file`, `edit_file`, `write_file`) with absolute paths inside {workspace.path}. "
                "Batch `read_file` calls in parallel so your reply finishes promptly. "
                "NEVER call MCP tools (including `agy-fast_fast/*`), `run_command`, or browser tools — "
                "they require interactive approval and will fail this turn."
            )
        return (
            "IMPORTANT (headless Antigravity sandbox): Use ONLY the built-in `read_file` tool "
            f"with absolute paths inside {workspace.path}. "
            "Batch `read_file` calls in parallel and inspect only the key files needed so your reply finishes promptly. "
            "NEVER call any MCP tools (including `agy-fast_fast/*`, `batch_search`, `quick_outline`, `read_slices`), "
            "`run_command`, browser tools, or edit/write tools — they require interactive approval and will fail this turn."
        )

    def build_command(self, req: DriverTurnRequest) -> tuple[list[str], str | None]:
        argv = list(self.command)
        # Honor the v3 dynamic timeout cap instead of any hardcoded 180s print-timeout.
        print_timeout = f"{max(30, int(req.timeout_sec) - 15)}s"
        argv, replaced_pt = replace_flag_value(argv, ("--print-timeout",), print_timeout)
        if not replaced_pt:
            argv.extend(["--print-timeout", print_timeout])

        ws = req.workspace
        ws_path = ws.path if ws and ws.mode in ("read_only", "read_write") else None
        is_rw = bool(ws and ws.mode == "read_write")
        if ws_path:
            if is_rw:
                argv, replaced_mode = replace_flag_value(argv, ("--mode",), "accept-edits")
                if not replaced_mode:
                    argv.extend(["--mode", "accept-edits"])
            if "--add-dir" not in argv:
                argv.extend(["--add-dir", ws_path])

        if req.session and req.session.session_id:
            sid = req.session.session_id
            return argv + ["--conversation", sid], sid
        return argv, None

    def parse_output(self, raw_stdout: str, *, fallback_session_id: str | None = None) -> DriverTurnResult:
        text, conv_id, meta = extract_agy_json_with_meta(raw_stdout)
        return DriverTurnResult(
            text=text,
            session_id=conv_id or fallback_session_id,
            model=str(meta.get("model") or ""),
            duration_sec=meta.get("duration_sec"),
            usage=meta.get("usage"),
        )

    def collect_telemetry(self) -> dict[str, Any] | None:
        if not self.command:
            return None
        return collect_agy_telemetry(self.command[0])
