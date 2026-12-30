"""Thin v1 HTTP API compatibility shim (/api/*) backed by Agent Hub v3 Services.

Keeps existing dev.agentbus.hub Android clients and legacy Web Hub routes working
unchanged on top of hub.sqlite during cutover. All auth, authorization, storage,
routing, and revocation delegate directly to v3 domain services.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import shutil
import sqlite3
import subprocess
import time
import urllib.parse
from typing import TYPE_CHECKING, Any, AsyncIterator

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from agent_hub import __version__
from agent_hub.server.auth import (
    LEGACY_SESSION_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SEC,
    AuthPrincipal,
    require_admin,
    require_owner,
)
from agent_hub.server.chats import ChatService
from agent_hub.server.errors import ApiError
from agent_hub.server.projects import effective_members_for_chat, slug_from_title, validate_slug
from agent_hub.server.store import OWNER_AGENT_ID, OWNER_PRINCIPAL_ID

if TYPE_CHECKING:
    from agent_hub.server.api import Services

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
_DELIVERY_STATE_MAP = {
    "queued": "queued_offline",
    "deferred": "queued_offline",
    "claimed": "delivered",
    "running": "processing",
    "succeeded": "replied",
    "failed": "failed",
    "timed_out": "failed",
    "cancelled": "failed",
    "skipped": "failed",
}


def _fmt_ist(ts: float | None) -> str:
    if ts is None or float(ts) <= 0:
        return ""
    return datetime.datetime.fromtimestamp(float(ts), tz=IST).strftime("%Y-%m-%d %H:%M:%S IST")


def _indicators_dict(raw: Any) -> dict[str, bool]:
    if isinstance(raw, dict):
        return {str(k): bool(v) for k, v in raw.items()}
    if isinstance(raw, list):
        return {str(k): True for k in raw if str(k)}
    return {}


def _v1_delivery_state(job_state: str) -> str:
    return _DELIVERY_STATE_MAP.get(str(job_state or ""), "failed")


def _v1_command_state(state: str) -> str:
    return "done" if state == "succeeded" else str(state or "queued")


def _v1_command_dict(cmd: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(cmd["command_id"]),
        "host": cmd["host_id"],
        "app": cmd["app"],
        "action": cmd["action"],
        "state": _v1_command_state(str(cmd["state"])),
        "result": cmd.get("result"),
        "error": str(cmd.get("error") or ""),
        "created_at": cmd.get("created_at"),
        "updated_at": cmd.get("updated_at"),
    }


def _try_qr_svg(text: str) -> str:
    qrencode = shutil.which("qrencode")
    if not qrencode or not text:
        return ""
    try:
        proc = subprocess.run(
            [qrencode, "-t", "SVG", "-o", "-", "--", text],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode == 0 and "<svg" in proc.stdout:
            return proc.stdout
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _resolve_chat_row(
    conn: sqlite3.Connection,
    project_slug: str,
    thread_id: str,
) -> sqlite3.Row | None:
    row = conn.execute(
        "SELECT * FROM chats WHERE project_id = ? AND slug = ? AND deleted = 0",
        (project_slug, thread_id),
    ).fetchone()
    if row is not None:
        return row
    return conn.execute(
        "SELECT * FROM chats WHERE project_id = ? AND chat_id = ? AND deleted = 0",
        (project_slug, thread_id),
    ).fetchone()


def _v1_policy_dict(conn: sqlite3.Connection, chat_row: sqlite3.Row) -> dict[str, Any]:
    mode = str(chat_row["membership_mode"])
    parts: list[str] = []
    if mode == "custom":
        parts = [
            str(r["agent_id"])
            for r in conn.execute(
                "SELECT agent_id FROM chat_members WHERE chat_id = ? AND is_member = 1 ORDER BY agent_id ASC",
                (chat_row["chat_id"],),
            ).fetchall()
        ]
    else:
        parts = sorted(effective_members_for_chat(conn, chat_row))
    return {
        "autonomy": str(chat_row["autonomy"]),
        "max_a2a_hops": int(chat_row["max_a2a_hops"]),
        "human_broadcast": bool(chat_row["human_broadcast"]),
        "title": str(chat_row["title"] or chat_row["slug"] or chat_row["chat_id"]),
        "membership": mode,
        "participants": parts,
    }


def _v1_host_dict(host: dict[str, Any], now: float) -> dict[str, Any]:
    last_seen = float(host.get("last_seen_at") or 0.0)
    age_sec = int(max(0.0, now - last_seen)) if last_seen > 0 else 0
    return {
        "host_id": host["host_id"],
        "label": host.get("label") or host["host_id"],
        "max_mode": host.get("max_mode") or "read_only",
        "online": bool(host.get("online")),
        "age_sec": age_sec,
    }


def _v1_instance_dict(worker: dict[str, Any]) -> dict[str, Any]:
    raw_tel = worker.get("telemetry") if isinstance(worker.get("telemetry"), dict) else {}
    tel_clean = {k: v for k, v in raw_tel.items() if k not in ("activity", "last_turn")}
    activity_out: dict[str, Any] | None = None
    raw_act = raw_tel.get("activity")
    if isinstance(raw_act, dict):
        activity_out = {
            "project": str(raw_act.get("project_id") or ""),
            "thread_id": str(raw_act.get("chat_id") or ""),
            "message_id": 0,
            "sender": str(raw_act.get("sender_id") or ""),
            "workspace_access": str(raw_act.get("workspace_access") or ""),
            "model": str(raw_act.get("model") or ""),
            "effort": str(raw_act.get("effort") or ""),
            "started_at": float(raw_act.get("started_at") or 0.0),
        }
    last_turn_out: dict[str, Any] | None = None
    raw_lt = raw_tel.get("last_turn")
    if isinstance(raw_lt, dict):
        last_turn_out = {
            "project": str(raw_lt.get("project_id") or ""),
            "thread_id": str(raw_lt.get("chat_id") or ""),
            "message_id": 0,
            "model": str(raw_lt.get("model") or ""),
            "duration_sec": raw_lt.get("duration_sec"),
            "status": str(raw_lt.get("status") or ""),
            "error": str(raw_lt.get("error") or ""),
            "usage": raw_lt.get("usage"),
        }
    return {
        "instance_id": worker["worker_id"],
        "agent": worker["agent_id"],
        "location": worker.get("location") or "local",
        "online": bool(worker.get("online")),
        "state": worker.get("state") or "idle",
        "age_sec": int(round(float(worker["age_sec"]))) if worker.get("age_sec") is not None else 0,
        "autonomy": "auto",
        "capabilities": worker.get("capabilities") or {},
        "activity": activity_out,
        "last_turn": last_turn_out,
        "telemetry": tel_clean or None,
    }


def _v1_project_summary(
    conn: sqlite3.Connection,
    proj: dict[str, Any],
    principal: AuthPrincipal,
    now: float,
) -> dict[str, Any]:
    slug = str(proj["project_id"])
    chats = conn.execute(
        "SELECT * FROM chats WHERE project_id = ? AND deleted = 0 AND archived = 0",
        (slug,),
    ).fetchall()
    unread = 0
    latest_row: sqlite3.Row | None = None
    latest_thread = ""
    cursor_pid = OWNER_PRINCIPAL_ID if principal.is_owner else principal.principal_id
    viewer_id = OWNER_AGENT_ID if principal.is_owner else (principal.agent_id or "")
    for crow in chats:
        if not ChatService.can_access_chat(conn, principal, crow):
            continue
        cid = str(crow["chat_id"])
        rc = conn.execute(
            "SELECT last_read_seq FROM read_cursors WHERE principal_id = ? AND chat_id = ?",
            (cursor_pid, cid),
        ).fetchone()
        last_read = int(rc["last_read_seq"] or 0) if rc else 0
        if int(crow["last_seq"] or 0) > last_read:
            unread += int(
                conn.execute(
                    "SELECT count(*) FROM messages WHERE chat_id = ? AND seq > ? AND sender_id != ?",
                    (cid, last_read, viewer_id),
                ).fetchone()[0]
            )
        mrow = conn.execute(
            "SELECT rowid AS rid, * FROM messages WHERE chat_id = ? ORDER BY seq DESC LIMIT 1",
            (cid,),
        ).fetchone()
        if mrow is not None and (latest_row is None or float(mrow["created_at"]) >= float(latest_row["created_at"])):
            latest_row = mrow
            latest_thread = str(crow["slug"] or cid)

    active_locks = int(
        conn.execute(
            "SELECT count(*) FROM locks WHERE project_id = ? AND expires_at > ?",
            (slug, now),
        ).fetchone()[0]
    )
    latest_msg: dict[str, Any] | None = None
    if latest_row is not None:
        recips = json.loads(latest_row["recipients_json"] or "[]")
        latest_msg = {
            "id": int(latest_row["rid"]),
            "thread_id": latest_thread,
            "from": str(latest_row["sender_id"]),
            "to": ",".join(recips) if recips else "all",
            "subject": str(latest_row["subject"] or ""),
            "created_at": _fmt_ist(float(latest_row["created_at"])),
        }
    return {
        "slug": slug,
        "title": proj.get("title") or slug,
        "host": proj.get("host_id") or "",
        "kind": proj.get("kind") or "workspace",
        "archived": bool(proj.get("archived")),
        "registered": True,
        "available": bool(proj.get("available", True)),
        "host_online": bool(proj.get("host_online", True)),
        "max_mode": proj.get("max_mode") or "read_only",
        "default_team": list(proj.get("default_team") or []),
        "workspace_auth": dict(proj.get("workspace_auth") or {}),
        "effective_workspace_auth": dict(proj.get("effective_workspace_auth") or {}),
        "auth_epoch": int(proj.get("auth_epoch") or 1),
        "indicators": _indicators_dict(proj.get("indicators")),
        "unread": unread,
        "needs_input": 0,
        "blocked": 0,
        "active_sessions": 0,
        "active_locks": active_locks,
        "latest_message": latest_msg,
    }


def _v1_message_dict(row: sqlite3.Row, thread_id: str, deliveries: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    recips = json.loads(row["recipients_json"] or "[]")
    out: dict[str, Any] = {
        "id": int(row["rid"]),
        "message_id": str(row["message_id"]),
        "chat_id": str(row["chat_id"]),
        "thread_id": thread_id,
        "from": str(row["sender_id"]),
        "to": ",".join(recips) if recips else "all",
        "kind": str(row["kind"]),
        "subject": str(row["subject"] or ""),
        "body": str(row["body"]),
        "created_at": _fmt_ist(float(row["created_at"])),
        "refs": json.loads(row["refs_json"] or "[]"),
    }
    if deliveries is not None:
        out["deliveries"] = deliveries
    return out


def register_compat_v1_routes(
    app: FastAPI,
    svc: Services,
    *,
    bootstrap: dict[str, Any],
) -> None:
    """Mount legacy v1 /api/* routes translating cleanly to Agent Hub v3 Services."""
    from agent_hub.server.api import _event_visible_to, _is_secure_cookie

    def _public_url() -> str:
        return (svc.config.public_url or str(bootstrap.get("public_url") or "")).rstrip("/")

    def current_principal(request: Request) -> AuthPrincipal:
        return svc.auth.authenticate_request(request)

    def _optional_principal(request: Request) -> AuthPrincipal | None:
        try:
            return svc.auth.authenticate_request(request)
        except ApiError:
            return None

    async def _read_json(request: Request) -> dict[str, Any]:
        try:
            raw = await request.json()
        except Exception as exc:
            raise ApiError(400, "invalid_json", "Malformed JSON body") from exc
        if not isinstance(raw, dict):
            raise ApiError(400, "invalid_json", "JSON body must be an object")
        return raw

    # -------------------- Public / Auth / Pairing / Devices / Tokens --------------------
    @app.get("/api/server-info")
    def compat_server_info() -> dict[str, Any]:
        return {
            "name": "Agent Hub",
            "version": __version__,
            "public_url": _public_url(),
            "pairing_enabled": True,
        }

    @app.post("/api/login")
    async def compat_login(request: Request, response: Response) -> dict[str, Any]:
        body = await _read_json(request)
        tok = str(body.get("token") or "").strip()
        svc.auth.authenticate_login_token(tok)
        cookie_val = svc.auth.issue_session_cookie_value()
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=cookie_val,
            max_age=SESSION_TTL_SEC,
            path="/",
            httponly=True,
            samesite="strict",
            secure=_is_secure_cookie(svc.config, request),
        )
        return {"ok": True}

    @app.post("/api/logout")
    def compat_logout(response: Response) -> dict[str, Any]:
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        response.delete_cookie(key=LEGACY_SESSION_COOKIE_NAME, path="/")
        return {"ok": True}

    @app.get("/api/auth/verify")
    def compat_auth_verify(principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        return {"ok": True, "role": principal.role}

    @app.post("/api/pairing-code")
    def compat_pairing_code(principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_admin(principal)
        code, exp = svc.auth.pairing.create()
        pub = _public_url()
        pair_url = f"agentbus://pair?server={urllib.parse.quote(pub, safe='')}&code={code}" if pub else f"agentbus://pair?code={code}"
        return {
            "code": code,
            "formattedCode": f"{code[:4]}-{code[4:]}",
            "expiresAt": int(exp * 1000),
            "servers": [pub] if pub else [],
            "pairUrl": pair_url,
            "qrSvg": _try_qr_svg(pair_url),
        }

    @app.post("/api/devices/register")
    async def compat_register_device(request: Request) -> dict[str, Any]:
        body = await _read_json(request)
        principal = _optional_principal(request)
        code = str(body.get("pairCode") or "").strip()
        if principal is not None and principal.role == "admin" and not code:
            code, _ = svc.auth.pairing.create()
        dev, raw = svc.auth.register_device(
            code=code,
            device_id=str(body.get("id") or ""),
            name=str(body.get("name") or ""),
            platform=str(body.get("platform") or "android"),
            version=str(body.get("version") or ""),
        )
        return {
            "ok": True,
            "device": dev,
            "deviceKey": raw,
            "serverUrl": _public_url(),
        }

    @app.get("/api/devices")
    def compat_list_devices(principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_admin(principal)
        return {"devices": svc.auth.list_devices()}

    @app.delete("/api/devices")
    def compat_delete_device(
        id: str = Query(default=""),
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_admin(principal)
        dev_id = id.strip()
        if not dev_id:
            raise ApiError(400, "invalid_request", "Query parameter 'id' is required")
        svc.auth.remove_device(dev_id)
        return {"ok": True, "removed": dev_id}

    @app.get("/api/agent-tokens")
    def compat_list_agent_tokens(principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_admin(principal)
        tokens = [
            {
                "id": c["credential_id"],
                "agent": c["agent_id"] or "",
                "name": c["label"] or c["display_name"],
                "created_at": _fmt_ist(c["created_at"]),
                "last_used_at": _fmt_ist(c["last_used_at"]) if c.get("last_used_at") else "",
            }
            for c in svc.auth.list_credentials()
            if c["role"] == "agent" and c.get("revoked_at") is None
        ]
        return {"tokens": tokens}

    @app.post("/api/agent-tokens", status_code=201)
    async def compat_create_agent_token(
        request: Request,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_admin(principal)
        body = await _read_json(request)
        aid = str(body.get("agent") or "").strip().lower()
        name = str(body.get("name") or aid).strip()
        rec, raw = svc.auth.create_credential(
            role="agent",
            display_name=name or aid,
            agent_id=aid,
            label=name or aid,
            scopes=["agent"],
        )
        return {
            "token": {
                "id": rec["credential_id"],
                "agent": rec["agent_id"],
                "name": rec["label"],
                "created_at": _fmt_ist(rec["created_at"]),
            },
            "agentToken": raw,
        }

    @app.delete("/api/agent-tokens")
    def compat_delete_agent_token(
        id: str = Query(default=""),
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_admin(principal)
        cred_id = id.strip()
        if not cred_id:
            raise ApiError(400, "invalid_request", "Query parameter 'id' is required")
        svc.auth.revoke_credential(cred_id)
        return {"ok": True}

    # -------------------- Overview, Catalog & Projects --------------------
    @app.get("/api/overview")
    def compat_overview(principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        now = time.time()
        projs = svc.projects.list_projects_for(principal)
        with svc.store.read_conn() as conn:
            proj_summaries = [_v1_project_summary(conn, p, principal, now) for p in projs]
            unread_messages: list[dict[str, Any]] = []
            cursor_pid = OWNER_PRINCIPAL_ID if principal.is_owner else principal.principal_id
            viewer_id = OWNER_AGENT_ID if principal.is_owner else (principal.agent_id or "")
            for p in projs:
                pid = str(p["project_id"])
                chats = conn.execute(
                    "SELECT * FROM chats WHERE project_id = ? AND deleted = 0 AND archived = 0 ORDER BY last_message_at DESC",
                    (pid,),
                ).fetchall()
                for crow in chats:
                    if len(unread_messages) >= 50:
                        break
                    if not ChatService.can_access_chat(conn, principal, crow):
                        continue
                    cid = str(crow["chat_id"])
                    rc = conn.execute(
                        "SELECT last_read_seq FROM read_cursors WHERE principal_id = ? AND chat_id = ?",
                        (cursor_pid, cid),
                    ).fetchone()
                    last_read = int(rc["last_read_seq"] or 0) if rc else 0
                    if int(crow["last_seq"] or 0) <= last_read:
                        continue
                    thread_id = str(crow["slug"] or cid)
                    mrows = conn.execute(
                        "SELECT rowid AS rid, * FROM messages WHERE chat_id = ? AND seq > ? AND sender_id != ? ORDER BY seq DESC LIMIT 10",
                        (cid, last_read, viewer_id),
                    ).fetchall()
                    for mr in mrows:
                        if len(unread_messages) >= 50:
                            break
                        recips = json.loads(mr["recipients_json"] or "[]")
                        unread_messages.append(
                            {
                                "project": pid,
                                "id": int(mr["rid"]),
                                "thread_id": thread_id,
                                "from": str(mr["sender_id"]),
                                "to": ",".join(recips) if recips else "all",
                                "kind": str(mr["kind"]),
                                "subject": str(mr["subject"] or ""),
                                "body": str(mr["body"]),
                                "created_at": _fmt_ist(float(mr["created_at"])),
                            }
                        )
            chat_slug_map = {
                str(r["chat_id"]): str(r["slug"] or r["chat_id"])
                for r in conn.execute("SELECT chat_id, slug FROM chats WHERE deleted = 0").fetchall()
            }

        open_jobs = svc.jobs.list_jobs_for(principal, limit=200)
        attention: list[dict[str, Any]] = []
        for j in open_jobs:
            if j["state"] in ("failed", "timed_out", "deferred"):
                attention.append(
                    {
                        "type": f"job_{j['state']}",
                        "severity": "high" if j["state"] in ("failed", "timed_out") else "medium",
                        "project": j["project_id"] or "",
                        "agent": j["agent_id"],
                        "session_id": j["job_id"],
                        "thread_id": chat_slug_map.get(j["chat_id"], j["chat_id"]),
                        "title": f"{j['agent_id']} job {j['state']}",
                        "detail": j["error_message"] or j["error_class"],
                    }
                )

        agents = svc.directory.list_agents(include_aliases=False)
        connected_agents = [
            {
                "agent": a["id"],
                "last_seen_at": _fmt_ist(now) if a["online"] else "",
                "age_sec": 0.0 if a["online"] else 9999.0,
                "online": bool(a["online"]),
                "last_action": "",
                "last_project": "",
            }
            for a in agents
            if a["kind"] == "agent"
        ]

        instances_out: list[dict[str, Any]] = []
        active_deliveries: list[dict[str, Any]] = []
        queued_by_agent: dict[str, int] = {}
        hosts_out: list[dict[str, Any]] = []
        discovered_count = 0
        if principal.is_owner:
            tel = svc.workers.get_telemetry()
            instances_out = [_v1_instance_dict(w) for w in tel["workers"]]
            queued_by_agent = dict(tel["queued_by_agent"])
            for idx, aj in enumerate(tel["active_jobs"], start=1):
                active_deliveries.append(
                    {
                        "delivery_id": idx,
                        "project": aj["project_id"] or "",
                        "thread_id": chat_slug_map.get(aj["chat_id"], aj["chat_id"]),
                        "message_id": 0,
                        "sender": "",
                        "agent": aj["agent_id"],
                        "instance_id": aj["worker_id"] or "",
                        "state": _v1_delivery_state(aj["state"]),
                        "workspace_access": aj["workspace_access"] or "",
                        "updated_at": float(aj["started_at"] or now),
                    }
                )
            raw_hosts = svc.projects.list_hosts()
            hosts_out = [_v1_host_dict(h, now) for h in raw_hosts]
            discovered_count = sum(len(h.get("workspaces") or []) for h in raw_hosts)

        return {
            "generated_at": _fmt_ist(now),
            "counts": {
                "projects": len(proj_summaries),
                "active_sessions": len(active_deliveries),
                "blocked_sessions": sum(1 for a in attention if a["severity"] == "high"),
                "needs_input": 0,
                "unread": sum(int(p["unread"]) for p in proj_summaries),
                "active_locks": sum(int(p["active_locks"]) for p in proj_summaries),
            },
            "sessions": [],
            "projects": proj_summaries,
            "attention": attention[:20],
            "unread_messages": unread_messages,
            "connected_agents": connected_agents,
            "instances": instances_out,
            "active_deliveries": active_deliveries,
            "queued_by_agent": queued_by_agent,
            "hosts": hosts_out,
            "discovered_count": discovered_count,
        }

    @app.get("/api/catalog")
    def compat_catalog(principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        now = time.time()
        projs = svc.projects.list_projects_for(principal, include_archived=True)
        with svc.store.read_conn() as conn:
            proj_summaries = [_v1_project_summary(conn, p, principal, now) for p in projs]
        reg_slugs = {p["slug"] for p in proj_summaries}
        hosts_out: list[dict[str, Any]] = []
        discovered_out: list[dict[str, Any]] = []
        if principal.is_owner:
            for h in svc.projects.list_hosts():
                hosts_out.append(_v1_host_dict(h, now))
                hlabel = h.get("label") or h["host_id"]
                for w in h.get("workspaces") or []:
                    discovered_out.append(
                        {
                            "host": h["host_id"],
                            "host_label": hlabel,
                            "slug": w["slug"],
                            "name": w.get("name") or w["slug"],
                            "root_label": w.get("root_label") or "",
                            "available": bool(w.get("available")),
                            "host_online": bool(h.get("online")),
                            "max_mode": w.get("max_mode") or h.get("max_mode") or "read_only",
                            "registered": w["slug"] in reg_slugs,
                            "indicators": _indicators_dict(w.get("indicators")),
                        }
                    )
        return {"hosts": hosts_out, "discovered": discovered_out, "projects": proj_summaries}

    @app.get("/api/projects")
    def compat_list_projects(principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        now = time.time()
        projs = svc.projects.list_projects_for(principal)
        with svc.store.read_conn() as conn:
            return {"projects": [_v1_project_summary(conn, p, principal, now) for p in projs]}

    @app.post("/api/projects/register", status_code=201)
    async def compat_register_project(
        request: Request,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_owner(principal)
        body = await _read_json(request)
        proj = svc.projects.register_project(body)
        with svc.store.read_conn() as conn:
            return _v1_project_summary(conn, proj, principal, time.time())

    @app.patch("/api/projects/{slug}")
    async def compat_patch_project(
        slug: str,
        request: Request,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_owner(principal)
        body = await _read_json(request)
        proj = svc.projects.update_project(slug, body)
        with svc.store.read_conn() as conn:
            return _v1_project_summary(conn, proj, principal, time.time())

    @app.delete("/api/projects/{slug}")
    def compat_delete_project(
        slug: str,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_owner(principal)
        svc.projects.remove_project(slug)
        return {"removed": True, "slug": slug}

    # -------------------- Project Board, Threads, Policies, Messages, Locks --------------------
    @app.get("/api/projects/{slug}/board")
    def compat_project_board(
        slug: str,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        now = time.time()
        proj = svc.projects.get_project_for(principal, slug)
        with svc.store.read_conn() as conn:
            proj_meta = _v1_project_summary(conn, proj, principal, now)
            chat_rows = conn.execute(
                "SELECT * FROM chats WHERE project_id = ? AND deleted = 0 ORDER BY pinned DESC, COALESCE(last_message_at, created_at) DESC",
                (slug,),
            ).fetchall()
            visible_chats = [c for c in chat_rows if ChatService.can_access_chat(conn, principal, c)]
            threads_out: list[dict[str, Any]] = []
            thread_policies: dict[str, dict[str, Any]] = {}
            cid_to_tid: dict[str, str] = {}
            for crow in visible_chats:
                cid = str(crow["chat_id"])
                tid = str(crow["slug"] or cid)
                cid_to_tid[cid] = tid
                cnt = int(conn.execute("SELECT count(*) FROM messages WHERE chat_id = ?", (cid,)).fetchone()[0])
                eff = sorted(effective_members_for_chat(conn, crow))
                pol = _v1_policy_dict(conn, crow)
                thread_policies[tid] = pol
                threads_out.append(
                    {
                        "thread_id": tid,
                        "chat_id": cid,
                        "title": pol["title"],
                        "message_count": cnt,
                        "last_at": _fmt_ist(crow["last_message_at"]),
                        "effective_participants": eff,
                    }
                )
            messages_out: list[dict[str, Any]] = []
            if cid_to_tid:
                marks = ",".join("?" for _ in cid_to_tid)
                mrows = conn.execute(
                    f"SELECT rowid AS rid, * FROM messages WHERE chat_id IN ({marks}) ORDER BY rowid ASC LIMIT 500",
                    list(cid_to_tid.keys()),
                ).fetchall()
                mids = [str(r["message_id"]) for r in mrows]
                del_by_mid: dict[str, list[dict[str, Any]]] = {}
                if mids:
                    jmarks = ",".join("?" for _ in mids)
                    for jr in conn.execute(
                        f"SELECT * FROM jobs WHERE message_id IN ({jmarks}) ORDER BY created_at ASC",
                        mids,
                    ).fetchall():
                        del_by_mid.setdefault(str(jr["message_id"]), []).append(
                            {
                                "agent": str(jr["agent_id"]),
                                "instance_id": str(jr["worker_id"] or ""),
                                "state": _v1_delivery_state(str(jr["state"])),
                                "error": str(jr["error_message"] or ""),
                                "workspace_access": str(jr["effective_workspace_access"] or jr["workspace_access_cap"] or ""),
                            }
                        )
                for mr in mrows:
                    tid = cid_to_tid[str(mr["chat_id"])]
                    messages_out.append(_v1_message_dict(mr, tid, del_by_mid.get(str(mr["message_id"]), [])))

            lock_rows = conn.execute(
                "SELECT * FROM locks WHERE project_id = ? AND expires_at > ? ORDER BY resource ASC",
                (slug, now),
            ).fetchall()
            active_locks = [
                {
                    "resource": str(lk["resource"]),
                    "owner": str(lk["owner_agent_id"]),
                    "reason": str(lk["reason"] or ""),
                    "expires_in_min": round(max(0.0, (float(lk["expires_at"]) - now) / 60.0), 1),
                }
                for lk in lock_rows
            ]

        return {
            "project": slug,
            "threads": threads_out,
            "messages": messages_out,
            "active_locks": active_locks,
            "policy": {
                "autonomy": "auto",
                "max_a2a_hops": svc.config.max_a2a_hops_default,
                "human_broadcast": True,
                "membership": "inherit",
                "participants": list(proj.get("default_team") or []),
            },
            "thread_policies": thread_policies,
            "project_meta": proj_meta,
        }

    @app.get("/api/projects/{slug}/events")
    def compat_project_events(
        slug: str,
        limit: int = Query(default=200, ge=1, le=500),
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        svc.projects.get_project_for(principal, slug)
        with svc.store.read_conn() as conn:
            rows = conn.execute(
                """SELECT event_id, event_type, project_id, chat_id, actor_id, visibility, payload_json, created_at
                   FROM audit_events
                   WHERE project_id = ?
                   ORDER BY event_id DESC
                   LIMIT ?""",
                (validate_slug(slug), limit),
            ).fetchall()
        events_out = []
        for r in rows:
            ev = {
                "event_id": int(r["event_id"]),
                "event_type": str(r["event_type"]),
                "project_id": r["project_id"],
                "chat_id": r["chat_id"],
                "actor_id": str(r["actor_id"] or ""),
                "visibility": str(r["visibility"]),
                "payload": json.loads(r["payload_json"] or "{}"),
                "created_at": _fmt_ist(float(r["created_at"])),
            }
            if _event_visible_to(svc, principal, ev):
                events_out.append(ev)
        return {"project": slug, "events": events_out}

    @app.get("/api/projects/{slug}/sessions")
    def compat_project_sessions(
        slug: str,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        svc.projects.get_project_for(principal, slug)
        return {"project": slug, "sessions": []}

    @app.post("/api/projects/{slug}/sessions/{sid}/control")
    async def compat_control_session(
        slug: str,
        sid: str,
        request: Request,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_owner(principal)
        body = await _read_json(request)
        action = str(body.get("action") or "").strip().lower()
        note = str(body.get("note") or "")
        if action in ("stop", "pause", "cancel"):
            try:
                job = svc.jobs.get_job_for(principal, sid)
                if job["project_id"] == slug and job["state"] in ("queued", "deferred", "claimed", "running"):
                    svc.jobs.cancel_job(principal, sid, reason=note or f"Session {action}")
            except ApiError:
                pass
        return {"ok": True, "session_id": sid, "action": action}

    @app.post("/api/projects/{slug}/threads", status_code=201)
    async def compat_create_thread(
        slug: str,
        request: Request,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_owner(principal)
        body = await _read_json(request)
        title = str(body.get("title") or "").strip()
        raw_tid = str(body.get("thread_id") or body.get("slug") or "").strip()
        tid = validate_slug(raw_tid) if raw_tid else slug_from_title(title or "chat")
        payload: dict[str, Any] = {
            "project_id": slug,
            "slug": tid,
            "title": title or tid,
            "autonomy": body.get("autonomy") or "auto",
            "human_broadcast": body.get("human_broadcast", True),
            "max_a2a_hops": int(body.get("max_a2a_hops", svc.config.max_a2a_hops_default)),
        }
        if body.get("membership"):
            payload["membership_mode"] = body["membership"]
        elif body.get("membership_mode"):
            payload["membership_mode"] = body["membership_mode"]
        if body.get("participants") is not None:
            payload["participants"] = body["participants"]
        chat = svc.chats.create_chat(payload)
        with svc.store.read_conn() as conn:
            crow = conn.execute("SELECT * FROM chats WHERE chat_id = ?", (chat["chat_id"],)).fetchone()
            pol = _v1_policy_dict(conn, crow)
        return {
            "project": slug,
            "thread_id": chat["slug"] or chat["chat_id"],
            "chat_id": chat["chat_id"],
            "policy": pol,
        }

    @app.get("/api/projects/{slug}/threads/{thread_id}/policy")
    def compat_get_thread_policy(
        slug: str,
        thread_id: str,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        with svc.store.read_conn() as conn:
            crow = _resolve_chat_row(conn, slug, thread_id)
            if not principal.is_owner:
                if not crow or not ChatService.can_access_chat(conn, principal, crow):
                    raise ApiError(403, "forbidden", "Not authorized to access this chat")
            if not crow:
                raise ApiError(404, "chat_not_found", f"Thread not found: {thread_id}")
            return _v1_policy_dict(conn, crow)

    @app.patch("/api/projects/{slug}/threads/{thread_id}/policy")
    async def compat_patch_thread_policy(
        slug: str,
        thread_id: str,
        request: Request,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_owner(principal)
        body = await _read_json(request)
        with svc.store.read_conn() as conn:
            crow = _resolve_chat_row(conn, slug, thread_id)
            if not crow:
                raise ApiError(404, "chat_not_found", f"Thread not found: {thread_id}")
            cid = str(crow["chat_id"])
        patch: dict[str, Any] = {}
        for k in ("autonomy", "max_a2a_hops", "human_broadcast", "title", "participants"):
            if k in body and body[k] is not None:
                patch[k] = body[k]
        if body.get("membership"):
            patch["membership_mode"] = body["membership"]
        elif body.get("membership_mode"):
            patch["membership_mode"] = body["membership_mode"]
        svc.chats.update_chat(cid, patch)
        with svc.store.read_conn() as conn:
            updated = conn.execute("SELECT * FROM chats WHERE chat_id = ?", (cid,)).fetchone()
            return _v1_policy_dict(conn, updated)

    @app.post("/api/projects/{slug}/messages")
    async def compat_post_message(
        slug: str,
        request: Request,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        body = await _read_json(request)
        thread_id = str(body.get("thread_id") or "general").strip() or "general"
        with svc.store.read_conn() as conn:
            crow = _resolve_chat_row(conn, slug, thread_id)
        if crow is None:
            if not principal.is_owner:
                raise ApiError(403, "forbidden", "Not authorized to post in this chat")
            chat = svc.chats.create_chat(
                {
                    "project_id": slug,
                    "slug": validate_slug(thread_id),
                    "title": str(body.get("thread_title") or thread_id),
                    "membership_mode": "inherit",
                }
            )
            cid = chat["chat_id"]
            eff_tid = chat["slug"] or cid
        else:
            cid = str(crow["chat_id"])
            eff_tid = str(crow["slug"] or cid)

        posted = svc.router.post_message(
            principal,
            cid,
            {
                "body": body.get("body"),
                "to": body.get("to"),
                "kind": body.get("kind") or "chat",
                "subject": body.get("subject") or "",
                "reply_to_message_id": body.get("reply_to_message_id"),
                "refs": body.get("refs") or [],
            },
        )
        msg = posted["message"]
        with svc.store.read_conn() as conn:
            rid = int(
                conn.execute("SELECT rowid FROM messages WHERE message_id = ?", (msg["message_id"],)).fetchone()[0]
            )
        return {
            "id": rid,
            "message_id": msg["message_id"],
            "chat_id": cid,
            "thread_id": eff_tid,
            "from": msg["sender_id"],
            "to": ",".join(msg["recipients"]) if msg["recipients"] else "all",
            "kind": msg["kind"],
            "subject": msg["subject"],
            "body": msg["body"],
            "created_at": _fmt_ist(msg["created_at"]),
            "refs": msg["refs"],
            "delivery": posted["delivery"],
        }

    @app.post("/api/projects/{slug}/unlock")
    async def compat_unlock(
        slug: str,
        request: Request,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        body = await _read_json(request)
        return svc.chats.release_lock(
            principal,
            slug,
            str(body.get("resource") or ""),
            force=bool(body.get("force")),
        )

    # -------------------- Owner-Only Native App Chats & Events Stream --------------------
    @app.get("/api/app-chats")
    def compat_app_chats(
        host: str | None = None,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_owner(principal)
        now = time.time()
        online_map = {h["host_id"]: bool(h["online"]) for h in svc.projects.list_hosts()}
        raw = svc.app_chats.get_app_chats(host_id=host or None)
        hosts_out: list[dict[str, Any]] = []
        for h in raw["hosts"]:
            data = h.get("data") if isinstance(h.get("data"), dict) else {}
            apps = data.get("apps") if isinstance(data.get("apps"), dict) else {}
            flat_chats: list[dict[str, Any]] = []
            seen_keys: set[tuple[str, str]] = set()
            for entries in apps.values():
                if isinstance(entries, list):
                    for x in entries:
                        if isinstance(x, dict):
                            k = (str(x.get("app") or ""), str(x.get("id") or ""))
                            if k not in seen_keys:
                                seen_keys.add(k)
                                flat_chats.append(x)
            raw_flat = data.get("chats")
            if isinstance(raw_flat, list):
                for x in raw_flat:
                    if isinstance(x, dict):
                        k = (str(x.get("app") or ""), str(x.get("id") or ""))
                        if k not in seen_keys:
                            seen_keys.add(k)
                            flat_chats.append(x)
            flat_chats.sort(key=lambda c: float(c.get("updated_at") or 0.0), reverse=True)
            hosts_out.append(
                {
                    "host_id": h["host_id"],
                    "label": h.get("label") or h["host_id"],
                    "max_mode": h.get("max_mode") or "read_only",
                    "host_online": online_map.get(h["host_id"], False),
                    "updated_at": h.get("updated_at") or now,
                    "status": data.get("status") if isinstance(data.get("status"), dict) else {},
                    "chats": flat_chats,
                }
            )
        return {"hosts": hosts_out}

    @app.post("/api/hosts/{host_id}/app-chats/action")
    async def compat_app_chat_action(
        host_id: str,
        request: Request,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> JSONResponse:
        require_owner(principal)
        body = await _read_json(request)
        app_name = str(body.get("app") or "").strip()
        action = str(body.get("action") or "").strip()
        wait_flag = body.get("wait", True) is not False
        default_wait = 45.0 if action in ("start", "send") else 30.0
        try:
            wait_sec = max(1.0, min(55.0, float(body.get("timeout", default_wait))))
        except (TypeError, ValueError):
            wait_sec = default_wait

        sid: int | None = None
        q: asyncio.Queue[dict[str, Any]] | None = None
        if wait_flag:
            sid, q = svc.events.subscribe()
        try:
            cmd = await asyncio.to_thread(
                svc.app_chats.create_command,
                host_id=host_id,
                app=app_name,
                action=action,
                payload=body,
                ttl_sec=max(60.0, wait_sec + 30.0),
            )
            cid = int(cmd["command_id"])
            if not wait_flag:
                return JSONResponse(status_code=202, content=_v1_command_dict(cmd))

            assert q is not None
            deadline = time.monotonic() + wait_sec
            cmd_state = await asyncio.to_thread(svc.app_chats.get_command, cid)
            while cmd_state["state"] in ("queued", "running") and time.monotonic() < deadline:
                rem = max(0.05, min(1.5, deadline - time.monotonic()))
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=rem)
                except asyncio.TimeoutError:
                    cmd_state = await asyncio.to_thread(svc.app_chats.get_command, cid)
                    continue
                payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
                if ev.get("event_type") == "host.command_completed" and int(payload.get("command_id") or -1) == cid:
                    cmd_state = await asyncio.to_thread(svc.app_chats.get_command, cid)
                    break

            st = cmd_state["state"]
            code = 200 if st == "succeeded" else (202 if st in ("queued", "running") else 502)
            return JSONResponse(status_code=code, content=_v1_command_dict(cmd_state))
        finally:
            if sid is not None:
                svc.events.unsubscribe(sid)

    @app.get("/api/host-commands/{cmd_id}")
    def compat_get_host_command(
        cmd_id: int,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_owner(principal)
        return _v1_command_dict(svc.app_chats.get_command(cmd_id))

    @app.get("/api/events/stream")
    async def compat_events_stream(
        timeout_sec: float = Query(default=25.0, ge=0.1, le=300.0),
        max_events: int | None = Query(default=None, ge=1, le=500),
        principal: AuthPrincipal = Depends(current_principal),
    ) -> StreamingResponse:
        async def _gen() -> AsyncIterator[str]:
            sid, q = svc.events.subscribe()
            deadline = time.monotonic() + timeout_sec
            sent = 0
            try:
                yield f"event: ready\ndata: {json.dumps({'version': 1})}\n\n"
                while time.monotonic() < deadline:
                    wait = max(0.05, min(15.0, deadline - time.monotonic()))
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=wait)
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    if not _event_visible_to(svc, principal, ev):
                        continue
                    yield f"event: update\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
                    sent += 1
                    if max_events is not None and sent >= max_events:
                        return
            finally:
                svc.events.unsubscribe(sid)

        return StreamingResponse(
            _gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
