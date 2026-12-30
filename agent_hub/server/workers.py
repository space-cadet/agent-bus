"""Workers, sanitized telemetry, and owner-only host App Chats command queue."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from agent_hub.server.auth import AuthService
from agent_hub.server.config import ServerConfig
from agent_hub.server.directory import normalize_agent_id
from agent_hub.server.errors import ApiError
from agent_hub.server.events import EventHub, record_event
from agent_hub.server.projects import validate_slug
from agent_hub.server.store import HubStore

APP_CHAT_APPS = ("codex", "agy-cli", "agy-desktop", "claude")
APP_CHAT_ACTIONS = ("refresh", "read", "start", "send", "stop", "archive", "rename")
WORKER_STATES = ("idle", "busy", "offline", "auth_required", "error")
WORKER_ID_RE = re.compile(r"^[a-zA-Z0-9_][a-zA-Z0-9_@.:-]{0,159}$")


def validate_worker_id(value: str) -> str:
    clean = str(value or "").strip()
    if not WORKER_ID_RE.match(clean):
        raise ApiError(400, "invalid_worker_id", f"Invalid worker_id: {value!r}")
    return clean


def _clean_short(value: Any, limit: int = 120) -> str:
    if value is None:
        return ""
    return " ".join(str(value).split())[:limit]


def _opt_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num or num in (float("inf"), float("-inf")):
        return None
    return num


def _opt_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def sanitize_usage(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    for k in (
        "input_tokens",
        "output_tokens",
        "thinking_tokens",
        "cache_read_tokens",
        "cache_creation_tokens",
        "total_tokens",
    ):
        v = _opt_int(raw.get(k))
        if v is not None and v >= 0:
            out[k] = v
    cost = _opt_float(raw.get("cost_usd"))
    if cost is not None and cost >= 0:
        out["cost_usd"] = round(cost, 6)
    return out or None


def sanitize_activity(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    for k in ("project_id", "chat_id", "job_id", "message_id", "sender_id", "workspace_access", "model", "effort", "phase"):
        v = _clean_short(raw.get(k), 120)
        if v:
            out[k] = v
    started = _opt_float(raw.get("started_at"))
    if started is not None and started > 0:
        out["started_at"] = started
    return out or None


def sanitize_last_turn(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    for k in ("project_id", "chat_id", "job_id", "message_id", "model", "effort", "status"):
        v = _clean_short(raw.get(k), 120)
        if v:
            out[k] = v
    err = _clean_short(raw.get("error"), 180)
    if err:
        out["error"] = err
    dur = _opt_float(raw.get("duration_sec"))
    if dur is not None and dur >= 0:
        out["duration_sec"] = round(dur, 2)
    finished = _opt_float(raw.get("finished_at"))
    if finished is not None and finished > 0:
        out["finished_at"] = finished
    usage = sanitize_usage(raw.get("usage"))
    if usage:
        out["usage"] = usage
    return out or None


def sanitize_quota_item(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    label = _clean_short(raw.get("label"), 60)
    if not label:
        return None
    item: dict[str, Any] = {"label": label}
    pct = _opt_float(raw.get("used_percent"))
    if pct is not None:
        item["used_percent"] = round(max(0.0, min(100.0, pct)), 1)
    win = _opt_int(raw.get("window_mins"))
    if win is not None and win > 0:
        item["window_mins"] = win
    resets = _opt_float(raw.get("resets_at"))
    if resets is not None and resets > 0:
        item["resets_at"] = resets
    rem = _clean_short(raw.get("remaining"), 60)
    if rem:
        item["remaining"] = rem
    status = _clean_short(raw.get("status"), 40)
    if status:
        item["status"] = status
    return item


def sanitize_usage_summary(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    for k in (
        "total_tokens",
        "lifetime_tokens",
        "peak_daily_tokens",
        "streak_days",
        "total_sessions",
        "total_messages",
    ):
        v = _opt_int(raw.get(k))
        if v is not None and v >= 0:
            out[k] = v
    for k in ("last_computed_date", "note", "source"):
        v = _clean_short(raw.get(k), 120)
        if v:
            out[k] = v
    updated = _opt_float(raw.get("updated_at"))
    if updated is not None and updated > 0:
        out["updated_at"] = updated
    return out or None


def sanitize_telemetry(raw: Any, existing: dict[str, Any] | None = None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return dict(existing) if isinstance(existing, dict) else {}
    out = dict(existing) if isinstance(existing, dict) else {}
    if "models" in raw and isinstance(raw["models"], list):
        models: list[str] = []
        seen: set[str] = set()
        for m in raw["models"][:60]:
            s = _clean_short(m, 100)
            if s and s not in seen:
                seen.add(s)
                models.append(s)
            if len(models) >= 40:
                break
        out["models"] = models
    for k in ("default_model", "models_source", "plan", "credits_balance", "quota_source"):
        if k in raw:
            out[k] = _clean_short(raw.get(k), 100 if k == "default_model" else 60)
    if "ordinary_usage_allowed" in raw:
        v = raw.get("ordinary_usage_allowed")
        out["ordinary_usage_allowed"] = v if isinstance(v, bool) else None
    if "quotas" in raw and isinstance(raw["quotas"], list):
        quotas = []
        for q in raw["quotas"][:12]:
            clean = sanitize_quota_item(q)
            if clean:
                quotas.append(clean)
            if len(quotas) >= 10:
                break
        out["quotas"] = quotas
    if "activity" in raw:
        act = sanitize_activity(raw.get("activity"))
        if act:
            out["activity"] = act
        else:
            out.pop("activity", None)
    if "last_turn" in raw:
        lt = sanitize_last_turn(raw.get("last_turn"))
        if lt:
            out["last_turn"] = lt
    if "usage_summary" in raw:
        us = sanitize_usage_summary(raw.get("usage_summary"))
        if us:
            out["usage_summary"] = us
        else:
            out.pop("usage_summary", None)
    if "probe_error" in raw:
        err = _clean_short(raw.get("probe_error"), 180)
        if err:
            out["probe_error"] = err
        else:
            out.pop("probe_error", None)
    for k in ("models_updated_at", "quota_updated_at"):
        if k in raw:
            ts_val = _opt_float(raw.get(k))
            if ts_val is not None and ts_val > 0:
                out[k] = ts_val
    out["updated_at"] = _opt_float(raw.get("updated_at")) or time.time()
    return out


def sanitize_app_chat_item(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    app = _clean_short(raw.get("app"), 24)
    cid = _clean_short(raw.get("id"), 120)
    if not app or not cid:
        return None
    item: dict[str, Any] = {
        "app": app,
        "id": cid,
        "title": _clean_short(raw.get("title") or cid, 140),
        "preview": _clean_short(raw.get("preview"), 260),
        "cwd": _clean_short(raw.get("cwd"), 220),
        "project": _clean_short(raw.get("project"), 80),
        "model": _clean_short(raw.get("model"), 100),
        "status": _clean_short(raw.get("status") or "idle", 40),
    }
    updated = _opt_float(raw.get("updated_at"))
    if updated is not None and updated > 0:
        item["updated_at"] = updated
    if isinstance(raw.get("archived"), bool):
        item["archived"] = raw["archived"]
    return item


class WorkerService:
    def __init__(
        self,
        store: HubStore,
        auth: AuthService,
        config: ServerConfig,
        events: EventHub,
    ) -> None:
        self.store = store
        self.auth = auth
        self.config = config
        self.events = events

    def _worker_to_dict(self, row: Any, now: float) -> dict[str, Any]:
        last_hb = float(row["last_heartbeat_at"] or 0.0)
        age = max(0.0, now - last_hb) if last_hb > 0 else None
        online = last_hb > 0 and age is not None and age < self.config.worker_online_ttl_sec and row["state"] != "offline"
        return {
            "worker_id": str(row["worker_id"]),
            "agent_id": str(row["agent_id"]),
            "host_id": row["host_id"],
            "location": str(row["location"] or "local"),
            "state": str(row["state"]),
            "online": online,
            "age_sec": round(age, 1) if age is not None else None,
            "active_job_id": row["active_job_id"],
            "auth_required": bool(row["auth_required"]),
            "auth_error": str(row["auth_error"] or ""),
            "capabilities": json.loads(row["capabilities_json"] or "{}"),
            "projects": json.loads(row["projects_json"] or '["*"]'),
            "telemetry": json.loads(row["telemetry_json"] or "{}"),
            "last_heartbeat_at": last_hb,
        }

    def enroll_worker(self, payload: dict[str, Any]) -> dict[str, Any]:
        worker_id = validate_worker_id(str(payload.get("worker_id") or ""))
        agent_id = normalize_agent_id(str(payload.get("agent_id") or ""))
        host_id = validate_slug(str(payload["host_id"])) if payload.get("host_id") else None
        location = _clean_short(payload.get("location") or "local", 40)
        projects = payload.get("projects") or ["*"]
        if not isinstance(projects, list) or not projects:
            raise ApiError(400, "invalid_projects", "projects must be a non-empty list")
        clean_projects = ["*" if str(p) == "*" else validate_slug(str(p)) for p in projects]
        caps = payload.get("capabilities") if isinstance(payload.get("capabilities"), dict) else {}
        now = time.time()
        with self.store.read_conn() as conn:
            if not conn.execute("SELECT 1 FROM agents WHERE agent_id = ? AND kind = 'agent'", (agent_id,)).fetchone():
                raise ApiError(404, "agent_not_found", f"Unknown agent: {agent_id}")
            if host_id and not conn.execute("SELECT 1 FROM hosts WHERE host_id = ?", (host_id,)).fetchone():
                raise ApiError(404, "host_not_found", f"Unknown host: {host_id}")
            existing = conn.execute("SELECT 1 FROM workers WHERE worker_id = ?", (worker_id,)).fetchone()
            if existing:
                raise ApiError(409, "worker_exists", f"Worker already enrolled: {worker_id}")
        cred, raw = self.auth.create_credential(
            role="worker",
            principal_id=f"worker:{worker_id}",
            display_name=worker_id,
            agent_id=agent_id,
            host_id=host_id,
            label=f"worker:{worker_id}",
            scopes=["worker"],
        )
        with self.store.write_tx() as conn:
            conn.execute(
                """INSERT INTO workers
                   (worker_id, agent_id, host_id, principal_id, location, state,
                    capabilities_json, projects_json, telemetry_json, last_heartbeat_at,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, 'idle', ?, ?, '{}', 0, ?, ?)""",
                (
                    worker_id,
                    agent_id,
                    host_id,
                    cred["principal_id"],
                    location,
                    json.dumps(caps),
                    json.dumps(clean_projects),
                    now,
                    now,
                ),
            )
            ev = record_event(
                conn,
                "worker.enrolled",
                visibility="admin",
                actor_id="deepak",
                payload={"worker_id": worker_id, "agent_id": agent_id, "host_id": host_id},
                created_at=now,
            )
        self.events.publish(ev)
        return {
            "worker_id": worker_id,
            "agent_id": agent_id,
            "host_id": host_id,
            "credential_id": cred["credential_id"],
            "token": raw,
        }

    def list_workers(self) -> list[dict[str, Any]]:
        now = time.time()
        with self.store.read_conn() as conn:
            rows = conn.execute("SELECT * FROM workers ORDER BY worker_id ASC").fetchall()
        return [self._worker_to_dict(r, now) for r in rows]

    def heartbeat(self, worker_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        published: list[dict[str, Any]] = []
        with self.store.write_tx() as conn:
            row = conn.execute("SELECT * FROM workers WHERE worker_id = ?", (worker_id,)).fetchone()
            if not row:
                raise ApiError(404, "worker_not_found", f"Worker not found: {worker_id}")
            state = str(payload.get("state") or row["state"] or "idle")
            if state not in WORKER_STATES:
                raise ApiError(400, "invalid_state", f"Invalid worker state: {state}")
            auth_req = int(row["auth_required"] or 0)
            auth_err = str(row["auth_error"] or "")
            if "auth_required" in payload and payload["auth_required"] is not None:
                auth_req = 1 if payload["auth_required"] else 0
                auth_err = _clean_short(payload.get("auth_error"), 240) if auth_req else ""
            existing_tel = json.loads(row["telemetry_json"] or "{}")
            tel = (
                sanitize_telemetry(payload["telemetry"], existing=existing_tel)
                if isinstance(payload.get("telemetry"), dict)
                else existing_tel
            )
            caps_json = (
                json.dumps(payload["capabilities"])
                if isinstance(payload.get("capabilities"), dict)
                else row["capabilities_json"]
            )
            projects_json = row["projects_json"]
            if isinstance(payload.get("projects"), list) and payload["projects"]:
                clean_p = ["*" if str(p) == "*" else validate_slug(str(p)) for p in payload["projects"]]
                projects_json = json.dumps(clean_p)
            conn.execute(
                """UPDATE workers
                   SET state = ?, auth_required = ?, auth_error = ?,
                       capabilities_json = ?, projects_json = ?, telemetry_json = ?,
                       last_heartbeat_at = ?, updated_at = ?
                   WHERE worker_id = ?""",
                (state, auth_req, auth_err, caps_json, projects_json, json.dumps(tel), now, now, worker_id),
            )
            cancel_rows = conn.execute(
                """SELECT job_id, chat_id, cancel_reason
                   FROM jobs
                   WHERE worker_id = ? AND cancel_requested = 1 AND cancel_notified = 0
                   ORDER BY updated_at ASC""",
                (worker_id,),
            ).fetchall()
            cancelled = [
                {
                    "job_id": str(r["job_id"]),
                    "chat_id": str(r["chat_id"]),
                    "reason": str(r["cancel_reason"] or "Cancelled"),
                }
                for r in cancel_rows
            ]
            if cancel_rows:
                conn.executemany(
                    "UPDATE jobs SET cancel_notified = 1 WHERE job_id = ?",
                    [(r["job_id"],) for r in cancel_rows],
                )
            published.append(
                record_event(
                    conn,
                    "worker.heartbeat",
                    visibility="admin",
                    actor_id=worker_id,
                    payload={"worker_id": worker_id, "state": state, "auth_required": bool(auth_req)},
                    created_at=now,
                )
            )
        self.events.publish_many(published)
        return {"ok": True, "worker_id": worker_id, "cancelled_jobs": cancelled}

    def get_telemetry(self) -> dict[str, Any]:
        now = time.time()
        with self.store.read_conn() as conn:
            wrows = conn.execute("SELECT * FROM workers ORDER BY worker_id ASC").fetchall()
            workers = [self._worker_to_dict(r, now) for r in wrows]
            active_rows = conn.execute(
                """SELECT job_id, chat_id, project_id, agent_id, worker_id, state,
                          effective_workspace_access, progress_note, started_at, lease_expires_at
                   FROM jobs
                   WHERE state IN ('claimed', 'running') AND cancel_requested = 0
                   ORDER BY updated_at DESC LIMIT 100"""
            ).fetchall()
            queued_rows = conn.execute(
                """SELECT agent_id, count(*) AS cnt FROM jobs
                   WHERE state IN ('queued', 'deferred') AND cancel_requested = 0
                   GROUP BY agent_id"""
            ).fetchall()
        return {
            "workers": workers,
            "active_jobs": [
                {
                    "job_id": str(r["job_id"]),
                    "chat_id": str(r["chat_id"]),
                    "project_id": r["project_id"],
                    "agent_id": str(r["agent_id"]),
                    "worker_id": r["worker_id"],
                    "state": str(r["state"]),
                    "workspace_access": r["effective_workspace_access"],
                    "progress_note": str(r["progress_note"] or ""),
                    "started_at": float(r["started_at"]) if r["started_at"] is not None else None,
                    "lease_expires_at": float(r["lease_expires_at"]) if r["lease_expires_at"] is not None else None,
                }
                for r in active_rows
            ],
            "queued_by_agent": {str(r["agent_id"]): int(r["cnt"]) for r in queued_rows},
        }


class HostAppChatService:
    def __init__(self, store: HubStore, events: EventHub) -> None:
        self.store = store
        self.events = events

    def sync_app_chats(self, host_id: str, data: dict[str, Any]) -> dict[str, Any]:
        hid = validate_slug(host_id)
        now = time.time()
        clean_apps: dict[str, list[dict[str, Any]]] = {}
        raw_apps = data.get("apps") if isinstance(data.get("apps"), dict) else data
        if isinstance(raw_apps, dict):
            for app_name in APP_CHAT_APPS:
                entries = raw_apps.get(app_name)
                if not isinstance(entries, list):
                    continue
                cleaned = [item for item in (sanitize_app_chat_item(x) for x in entries[:200]) if item]
                clean_apps[app_name] = cleaned
        clean_status: dict[str, dict[str, Any]] = {}
        raw_status = data.get("status") if isinstance(data.get("status"), dict) else {}
        for app_name in APP_CHAT_APPS:
            st = raw_status.get(app_name)
            if not isinstance(st, dict):
                continue
            item: dict[str, Any] = {
                "available": bool(st.get("available")),
                "error": _clean_short(st.get("error"), 180),
                "count": max(0, _opt_int(st.get("count")) or 0),
            }
            upd = _opt_float(st.get("updated_at"))
            if upd is not None and upd > 0:
                item["updated_at"] = upd
            clean_status[app_name] = item
        payload = {"apps": clean_apps, "status": clean_status, "updated_at": now}
        with self.store.write_tx() as conn:
            if not conn.execute("SELECT 1 FROM hosts WHERE host_id = ?", (hid,)).fetchone():
                raise ApiError(404, "host_not_found", f"Unknown host: {hid}")
            conn.execute(
                """INSERT INTO host_app_chats(host_id, data_json, updated_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(host_id) DO UPDATE SET
                     data_json = excluded.data_json,
                     updated_at = excluded.updated_at""",
                (hid, json.dumps(payload), now),
            )
            ev = record_event(
                conn,
                "host.app_chats_synced",
                visibility="admin",
                actor_id=hid,
                payload={"host_id": hid},
                created_at=now,
            )
        self.events.publish(ev)
        return {"ok": True, "host_id": hid, "updated_at": now}

    def get_app_chats(self, host_id: str | None = None) -> dict[str, Any]:
        with self.store.read_conn() as conn:
            if host_id:
                rows = conn.execute(
                    """SELECT h.host_id, h.label, h.max_mode, h.last_seen_at, a.data_json, a.updated_at
                       FROM hosts h
                       LEFT JOIN host_app_chats a ON a.host_id = h.host_id
                       WHERE h.host_id = ?""",
                    (validate_slug(host_id),),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT h.host_id, h.label, h.max_mode, h.last_seen_at, a.data_json, a.updated_at
                       FROM hosts h
                       LEFT JOIN host_app_chats a ON a.host_id = h.host_id
                       ORDER BY h.host_id ASC"""
                ).fetchall()
        return {
            "hosts": [
                {
                    "host_id": str(r["host_id"]),
                    "label": str(r["label"] or r["host_id"]),
                    "max_mode": str(r["max_mode"]),
                    "updated_at": float(r["updated_at"]) if r["updated_at"] is not None else None,
                    "data": json.loads(r["data_json"] or '{"apps": {}}'),
                }
                for r in rows
            ]
        }

    def create_command(
        self,
        *,
        host_id: str,
        app: str,
        action: str,
        payload: dict[str, Any] | None = None,
        ttl_sec: float = 120.0,
    ) -> dict[str, Any]:
        hid = validate_slug(host_id)
        if app not in APP_CHAT_APPS:
            raise ApiError(400, "invalid_app", f"Unsupported app: {app}")
        if action not in APP_CHAT_ACTIONS:
            raise ApiError(400, "invalid_action", f"Unsupported action: {action}")
        now = time.time()
        exp = now + max(10.0, min(600.0, float(ttl_sec)))
        with self.store.write_tx() as conn:
            if not conn.execute("SELECT 1 FROM hosts WHERE host_id = ?", (hid,)).fetchone():
                raise ApiError(404, "host_not_found", f"Unknown host: {hid}")
            cur = conn.execute(
                """INSERT INTO host_commands
                   (host_id, app, action, payload_json, state, result_json, error, created_at, updated_at, expires_at)
                   VALUES (?, ?, ?, ?, 'queued', NULL, NULL, ?, ?, ?)""",
                (hid, app, action, json.dumps(payload or {}), now, now, exp),
            )
            cmd_id = int(cur.lastrowid)
            ev = record_event(
                conn,
                "host.command_queued",
                visibility="admin",
                actor_id="deepak",
                payload={"command_id": cmd_id, "host_id": hid, "app": app, "action": action},
                created_at=now,
            )
        self.events.publish(ev)
        return self.get_command(cmd_id)

    def poll_command(self, host_id: str) -> dict[str, Any] | None:
        hid = validate_slug(host_id)
        now = time.time()
        with self.store.write_tx() as conn:
            conn.execute(
                "UPDATE host_commands SET state = 'failed', error = 'Command expired', updated_at = ? WHERE host_id = ? AND state = 'queued' AND expires_at <= ?",
                (now, hid, now),
            )
            row = conn.execute(
                """SELECT * FROM host_commands
                   WHERE host_id = ? AND state = 'queued'
                   ORDER BY command_id ASC LIMIT 1""",
                (hid,),
            ).fetchone()
            if not row:
                return None
            conn.execute(
                "UPDATE host_commands SET state = 'running', updated_at = ? WHERE command_id = ?",
                (now, row["command_id"]),
            )
            return {
                "command_id": int(row["command_id"]),
                "host_id": hid,
                "app": str(row["app"]),
                "action": str(row["action"]),
                "payload": json.loads(row["payload_json"] or "{}"),
                "expires_at": float(row["expires_at"]),
            }

    def complete_command(
        self,
        host_id: str,
        command_id: int,
        *,
        ok: bool,
        result: Any = None,
        error: str = "",
    ) -> dict[str, Any]:
        hid = validate_slug(host_id)
        now = time.time()
        with self.store.write_tx() as conn:
            row = conn.execute(
                "SELECT command_id FROM host_commands WHERE command_id = ? AND host_id = ?",
                (int(command_id), hid),
            ).fetchone()
            if not row:
                raise ApiError(404, "command_not_found", f"Command not found: {command_id}")
            state = "succeeded" if ok else "failed"
            conn.execute(
                """UPDATE host_commands
                   SET state = ?, result_json = ?, error = ?, updated_at = ?
                   WHERE command_id = ?""",
                (
                    state,
                    json.dumps(result) if result is not None else None,
                    _clean_short(error, 300) if not ok else None,
                    now,
                    int(command_id),
                ),
            )
            ev = record_event(
                conn,
                "host.command_completed",
                visibility="admin",
                actor_id=hid,
                payload={"command_id": int(command_id), "state": state},
                created_at=now,
            )
        self.events.publish(ev)
        return self.get_command(int(command_id))

    def get_command(self, command_id: int) -> dict[str, Any]:
        with self.store.read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM host_commands WHERE command_id = ?", (int(command_id),)
            ).fetchone()
        if not row:
            raise ApiError(404, "command_not_found", f"Command not found: {command_id}")
        return {
            "command_id": int(row["command_id"]),
            "host_id": str(row["host_id"]),
            "app": str(row["app"]),
            "action": str(row["action"]),
            "payload": json.loads(row["payload_json"] or "{}"),
            "state": str(row["state"]),
            "result": json.loads(row["result_json"]) if row["result_json"] is not None else None,
            "error": row["error"],
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
            "expires_at": float(row["expires_at"]),
        }
