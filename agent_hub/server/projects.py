"""Hosts, workspace catalog, projects, decoupled team/workspace permissions, and revocation."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from typing import Any

from agent_hub.server.auth import AuthPrincipal, AuthService
from agent_hub.server.errors import ApiError
from agent_hub.server.events import EventHub, record_event
from agent_hub.server.store import HubStore

WORKSPACE_MODES = ("chat_only", "read_only", "read_write")
WORKSPACE_RANK = {"chat_only": 0, "read_only": 1, "read_write": 2}
WORKSPACE_BY_RANK = {0: "chat_only", 1: "read_only", 2: "read_write"}
PROJECT_KINDS = ("workspace", "discussion")
SLUG_RE = re.compile(r"^[a-zA-Z0-9_][a-zA-Z0-9_.:-]{0,119}$")


def min_workspace_mode(a: str, b: str) -> str:
    return WORKSPACE_BY_RANK[min(WORKSPACE_RANK.get(a, 0), WORKSPACE_RANK.get(b, 0))]


def clean_title(value: str) -> str:
    return " ".join(str(value or "").split())[:120]


def validate_slug(value: str) -> str:
    clean = str(value or "").strip()
    if not SLUG_RE.match(clean):
        raise ApiError(400, "invalid_slug", f"Invalid identifier: {value!r}")
    return clean


def slug_from_title(title: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", str(title or "").strip().lower()).strip("-")
    if not cleaned:
        raise ApiError(400, "invalid_title", "Title must contain alphanumeric characters")
    if not cleaned[0].isalnum():
        cleaned = "p-" + cleaned
    return validate_slug(cleaned[:120])


def effective_members_for_chat(conn: sqlite3.Connection, chat_row: sqlite3.Row) -> set[str]:
    project_id = chat_row["project_id"]
    if project_id:
        prow = conn.execute(
            "SELECT removed FROM projects WHERE project_id = ?", (project_id,)
        ).fetchone()
        if not prow or int(prow["removed"] or 0) == 1:
            return set()
    mode = str(chat_row["membership_mode"])
    if mode == "inherit":
        if not project_id:
            return set()
        rows = conn.execute(
            "SELECT agent_id FROM project_members WHERE project_id = ? AND in_default_team = 1",
            (project_id,),
        ).fetchall()
        return {str(r["agent_id"]) for r in rows}
    if mode == "custom":
        rows = conn.execute(
            "SELECT agent_id FROM chat_members WHERE chat_id = ? AND is_member = 1",
            (chat_row["chat_id"],),
        ).fetchall()
        return {str(r["agent_id"]) for r in rows}
    if mode == "all":
        rows = conn.execute(
            "SELECT agent_id FROM agents WHERE kind = 'agent' AND active = 1"
        ).fetchall()
        return {str(r["agent_id"]) for r in rows}
    return set()


def effective_workspace_access(
    conn: sqlite3.Connection,
    project_id: str | None,
    agent_id: str,
    host_id: str | None,
) -> tuple[str, int]:
    """Compute effective workspace access intersected with host ceiling, availability, and cloud rule."""
    if not project_id:
        return "chat_only", 1
    prow = conn.execute(
        "SELECT kind, host_id, removed, auth_epoch FROM projects WHERE project_id = ?",
        (project_id,),
    ).fetchone()
    if not prow:
        return "chat_only", 1
    epoch = int(prow["auth_epoch"] or 1)
    if int(prow["removed"] or 0) == 1 or prow["kind"] != "workspace":
        return "chat_only", epoch
    arow = conn.execute("SELECT is_cloud FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
    if arow and int(arow["is_cloud"] or 0) == 1:
        return "chat_only", epoch
    if not prow["host_id"] or not host_id or prow["host_id"] != host_id:
        return "chat_only", epoch
    mrow = conn.execute(
        "SELECT workspace_access FROM project_members WHERE project_id = ? AND agent_id = ?",
        (project_id, agent_id),
    ).fetchone()
    requested = str(mrow["workspace_access"]) if mrow else "chat_only"
    if requested not in WORKSPACE_RANK:
        return "chat_only", epoch
    wrow = conn.execute(
        "SELECT max_mode, available FROM host_workspaces WHERE host_id = ? AND slug = ?",
        (prow["host_id"], project_id),
    ).fetchone()
    if not wrow or int(wrow["available"] or 0) == 0:
        return "chat_only", epoch
    ceiling = str(wrow["max_mode"]) if wrow["max_mode"] in WORKSPACE_RANK else "read_only"
    return min_workspace_mode(requested, ceiling), epoch


def enqueue_workspace_cap(
    conn: sqlite3.Connection,
    project_id: str | None,
    agent_id: str,
) -> str:
    if not project_id:
        return "chat_only"
    prow = conn.execute(
        "SELECT kind, host_id, removed FROM projects WHERE project_id = ?",
        (project_id,),
    ).fetchone()
    if not prow or int(prow["removed"] or 0) == 1 or prow["kind"] != "workspace":
        return "chat_only"
    arow = conn.execute("SELECT is_cloud FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
    if arow and int(arow["is_cloud"] or 0) == 1:
        return "chat_only"
    mrow = conn.execute(
        "SELECT workspace_access FROM project_members WHERE project_id = ? AND agent_id = ?",
        (project_id, agent_id),
    ).fetchone()
    requested = str(mrow["workspace_access"]) if mrow else "chat_only"
    if requested not in WORKSPACE_RANK:
        return "chat_only"
    wrow = conn.execute(
        "SELECT max_mode, available FROM host_workspaces WHERE host_id = ? AND slug = ?",
        (prow["host_id"], project_id),
    ).fetchone()
    if not wrow or int(wrow["available"] or 0) == 0:
        return "chat_only"
    ceiling = str(wrow["max_mode"]) if wrow["max_mode"] in WORKSPACE_RANK else "read_only"
    return min_workspace_mode(requested, ceiling)


def enforce_project_downgrades(
    conn: sqlite3.Connection,
    project_id: str,
    new_effective_modes: dict[str, str],
    now: float,
    *,
    reason: str = "Workspace access revoked",
) -> list[dict[str, Any]]:
    """Cancel active jobs exceeding new_effective_modes and clamp queued jobs."""
    events: list[dict[str, Any]] = []
    active_rows = conn.execute(
        """SELECT job_id, chat_id, agent_id, worker_id, effective_workspace_access
           FROM jobs
           WHERE project_id = ? AND state IN ('claimed', 'running') AND cancel_requested = 0""",
        (project_id,),
    ).fetchall()
    for r in active_rows:
        granted = r["effective_workspace_access"] or "chat_only"
        allowed = new_effective_modes.get(str(r["agent_id"]), "chat_only")
        if WORKSPACE_RANK.get(granted, 0) > WORKSPACE_RANK.get(allowed, 0):
            conn.execute(
                """UPDATE jobs
                   SET state = 'cancelled', cancel_requested = 1, cancel_reason = ?,
                       cancel_notified = 0, error_class = 'revoked', error_code = 'access_revoked',
                       error_message = ?, finished_at = ?, updated_at = ?
                   WHERE job_id = ?""",
                (reason, reason, now, now, r["job_id"]),
            )
            if r["worker_id"]:
                conn.execute(
                    """UPDATE workers
                       SET active_job_id = CASE WHEN active_job_id = ? THEN NULL ELSE active_job_id END,
                           state = CASE WHEN active_job_id = ? AND state = 'busy' THEN 'idle' ELSE state END,
                           updated_at = ?
                       WHERE worker_id = ?""",
                    (r["job_id"], r["job_id"], now, r["worker_id"]),
                )
            events.append(
                record_event(
                    conn,
                    "job.cancelled",
                    visibility="chat",
                    project_id=project_id,
                    chat_id=str(r["chat_id"]),
                    actor_id="system",
                    payload={"job_id": r["job_id"], "agent_id": r["agent_id"], "worker_id": r["worker_id"], "reason": reason},
                    created_at=now,
                )
            )
    queued_rows = conn.execute(
        """SELECT job_id, agent_id, workspace_access_cap
           FROM jobs
           WHERE project_id = ? AND state IN ('queued', 'deferred') AND cancel_requested = 0""",
        (project_id,),
    ).fetchall()
    for r in queued_rows:
        allowed = new_effective_modes.get(str(r["agent_id"]), "chat_only")
        cur_cap = str(r["workspace_access_cap"] or "chat_only")
        new_cap = min_workspace_mode(cur_cap, allowed)
        if new_cap != cur_cap:
            conn.execute(
                "UPDATE jobs SET workspace_access_cap = ?, updated_at = ? WHERE job_id = ?",
                (new_cap, now, r["job_id"]),
            )
    return events


def revoke_ineligible_project_jobs(
    conn: sqlite3.Connection,
    project_id: str,
    now: float,
    *,
    reason: str = "Agent is no longer authorized in this room",
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    prow = conn.execute(
        "SELECT removed FROM projects WHERE project_id = ?", (project_id,)
    ).fetchone()
    proj_removed = not prow or int(prow["removed"] or 0) == 1
    rows = conn.execute(
        """SELECT job_id, chat_id, agent_id, worker_id, state
           FROM jobs
           WHERE project_id = ? AND state IN ('queued', 'deferred', 'claimed', 'running')
             AND cancel_requested = 0""",
        (project_id,),
    ).fetchall()
    chat_cache: dict[str, tuple[str, set[str]]] = {}
    for r in rows:
        cid = str(r["chat_id"])
        if cid not in chat_cache:
            crow = conn.execute("SELECT * FROM chats WHERE chat_id = ?", (cid,)).fetchone()
            if not crow or int(crow["deleted"] or 0) == 1:
                chat_cache[cid] = ("manual", set())
            else:
                chat_cache[cid] = (str(crow["autonomy"]), effective_members_for_chat(conn, crow))
        autonomy, members = chat_cache[cid]
        if proj_removed or autonomy != "auto" or str(r["agent_id"]) not in members:
            conn.execute(
                """UPDATE jobs
                   SET state = 'cancelled', cancel_requested = 1, cancel_reason = ?,
                       cancel_notified = 0, error_class = 'revoked', error_code = 'membership_revoked',
                       error_message = ?, finished_at = ?, updated_at = ?
                   WHERE job_id = ?""",
                (reason, reason, now, now, r["job_id"]),
            )
            if r["worker_id"]:
                conn.execute(
                    """UPDATE workers
                       SET active_job_id = CASE WHEN active_job_id = ? THEN NULL ELSE active_job_id END,
                           state = CASE WHEN active_job_id = ? AND state = 'busy' THEN 'idle' ELSE state END,
                           updated_at = ?
                       WHERE worker_id = ?""",
                    (r["job_id"], r["job_id"], now, r["worker_id"]),
                )
            events.append(
                record_event(
                    conn,
                    "job.cancelled",
                    visibility="chat",
                    project_id=project_id,
                    chat_id=cid,
                    actor_id="system",
                    payload={"job_id": r["job_id"], "agent_id": r["agent_id"], "worker_id": r["worker_id"], "reason": reason},
                    created_at=now,
                )
            )
    return events


class ProjectService:
    def __init__(
        self,
        store: HubStore,
        auth: AuthService,
        events: EventHub,
        *,
        host_online_ttl_sec: int = 180,
    ) -> None:
        self.store = store
        self.auth = auth
        self.events = events
        self.host_online_ttl_sec = host_online_ttl_sec

    def _host_online(self, last_seen_at: float | None, now: float) -> bool:
        return (now - float(last_seen_at or 0.0)) < self.host_online_ttl_sec

    def enroll_host(
        self,
        *,
        host_id: str,
        label: str = "",
        max_mode: str = "read_only",
    ) -> dict[str, Any]:
        hid = validate_slug(host_id)
        if max_mode not in WORKSPACE_MODES:
            raise ApiError(400, "invalid_mode", f"Invalid max_mode: {max_mode}")
        now = time.time()
        clean_lbl = clean_title(label) or hid
        with self.store.write_tx() as conn:
            conn.execute(
                """INSERT INTO hosts(host_id, label, max_mode, last_seen_at, meta_json, created_at, updated_at)
                   VALUES (?, ?, ?, ?, '{}', ?, ?)
                   ON CONFLICT(host_id) DO UPDATE SET
                     label = excluded.label,
                     max_mode = excluded.max_mode,
                     updated_at = excluded.updated_at""",
                (hid, clean_lbl, max_mode, now, now, now),
            )
        cred, raw = self.auth.create_credential(
            role="host",
            display_name=clean_lbl,
            host_id=hid,
            label=f"host:{hid}",
            scopes=["host"],
        )
        return {
            "host_id": hid,
            "label": clean_lbl,
            "max_mode": max_mode,
            "credential_id": cred["credential_id"],
            "token": raw,
        }

    def list_hosts(self) -> list[dict[str, Any]]:
        now = time.time()
        with self.store.read_conn() as conn:
            hrows = conn.execute("SELECT * FROM hosts ORDER BY host_id ASC").fetchall()
            out: list[dict[str, Any]] = []
            for h in hrows:
                wrows = conn.execute(
                    "SELECT * FROM host_workspaces WHERE host_id = ? ORDER BY slug ASC",
                    (h["host_id"],),
                ).fetchall()
                online = self._host_online(h["last_seen_at"], now)
                out.append(
                    {
                        "host_id": str(h["host_id"]),
                        "label": str(h["label"] or h["host_id"]),
                        "max_mode": str(h["max_mode"]),
                        "online": online,
                        "last_seen_at": float(h["last_seen_at"] or 0.0),
                        "workspaces": [
                            {
                                "slug": str(w["slug"]),
                                "name": str(w["name"] or w["slug"]),
                                "root_label": str(w["root_label"] or ""),
                                "indicators": json.loads(w["indicators_json"] or "[]"),
                                "available": bool(w["available"]) and online,
                                "max_mode": str(w["max_mode"]),
                                "updated_at": float(w["updated_at"]),
                            }
                            for w in wrows
                        ],
                    }
                )
            return out

    def sync_host_workspaces(self, host_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        hid = validate_slug(host_id)
        max_mode = str(payload.get("max_mode") or "read_only")
        if max_mode not in WORKSPACE_MODES:
            raise ApiError(400, "invalid_mode", f"Invalid max_mode: {max_mode}")
        raw_items = payload.get("workspaces") or []
        if not isinstance(raw_items, list):
            raise ApiError(400, "invalid_request", "workspaces must be a list")
        now = time.time()
        normalized: list[tuple[Any, ...]] = []
        seen_slugs: set[str] = set()
        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            slug = validate_slug(str(entry.get("slug", "")))
            if slug in seen_slugs:
                continue
            seen_slugs.add(slug)
            entry_mode = str(entry.get("max_mode") or max_mode)
            if entry_mode not in WORKSPACE_MODES:
                entry_mode = max_mode
            entry_mode = min_workspace_mode(entry_mode, max_mode)
            indicators = entry.get("indicators") or []
            if isinstance(indicators, dict):
                ind_list = [str(k)[:40] for k, v in indicators.items() if v][:16]
            elif isinstance(indicators, list):
                ind_list = [str(x)[:40] for x in indicators[:16]]
            else:
                ind_list = []
            normalized.append(
                (
                    hid,
                    slug,
                    clean_title(str(entry.get("name") or slug)) or slug,
                    clean_title(str(entry.get("root_label") or "")),
                    json.dumps(ind_list),
                    1 if entry.get("available", True) else 0,
                    entry_mode,
                    now,
                )
            )
        published: list[dict[str, Any]] = []
        with self.store.write_tx() as conn:
            hrow = conn.execute("SELECT label FROM hosts WHERE host_id = ?", (hid,)).fetchone()
            if not hrow:
                raise ApiError(404, "host_not_found", f"Unknown host: {hid}")
            label = clean_title(str(payload.get("label") or hrow["label"])) or hid
            conn.execute(
                "UPDATE hosts SET label = ?, max_mode = ?, last_seen_at = ?, updated_at = ? WHERE host_id = ?",
                (label, max_mode, now, now, hid),
            )
            conn.execute("DELETE FROM host_workspaces WHERE host_id = ?", (hid,))
            conn.executemany(
                """INSERT INTO host_workspaces
                   (host_id, slug, name, root_label, indicators_json, available, max_mode, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                normalized,
            )
            new_by_slug = {row[1]: (row[5], row[6]) for row in normalized}
            prows = conn.execute(
                "SELECT project_id FROM projects WHERE host_id = ? AND kind = 'workspace' AND removed = 0",
                (hid,),
            ).fetchall()
            for prow in prows:
                pid = str(prow["project_id"])
                avail, cat_mode = new_by_slug.get(pid, (0, max_mode))
                mrows = conn.execute(
                    "SELECT agent_id, workspace_access FROM project_members WHERE project_id = ?",
                    (pid,),
                ).fetchall()
                eff_modes = {
                    str(mr["agent_id"]): (min_workspace_mode(str(mr["workspace_access"]), cat_mode) if avail else "chat_only")
                    for mr in mrows
                }
                evs = enforce_project_downgrades(
                    conn, pid, eff_modes, now, reason="Workspace access revoked by host ceiling"
                )
                if evs:
                    conn.execute(
                        "UPDATE projects SET auth_epoch = auth_epoch + 1, updated_at = ? WHERE project_id = ?",
                        (now, pid),
                    )
                    published.extend(evs)
            published.append(
                record_event(
                    conn,
                    "host.workspaces_synced",
                    visibility="admin",
                    actor_id=hid,
                    payload={"host_id": hid, "count": len(normalized), "max_mode": max_mode},
                    created_at=now,
                )
            )
        self.events.publish_many(published)
        return {"ok": True, "host_id": hid, "count": len(normalized), "max_mode": max_mode}

    def _validate_team_and_auth(
        self,
        conn: sqlite3.Connection,
        team: list[str],
        workspace_auth: dict[str, str],
        kind: str,
        host_max: str,
    ) -> tuple[list[str], dict[str, str]]:
        clean_team: list[str] = []
        seen: set[str] = set()
        for raw_agent in team:
            aid = str(raw_agent or "").strip().lower()
            if not aid or aid in seen:
                continue
            if not conn.execute("SELECT 1 FROM agents WHERE agent_id = ? AND kind != 'system'", (aid,)).fetchone():
                raise ApiError(400, "unknown_agent", f"Unknown agent in default_team: {aid}")
            seen.add(aid)
            clean_team.append(aid)
        clean_auth: dict[str, str] = {}
        for raw_agent, mode in workspace_auth.items():
            aid = str(raw_agent or "").strip().lower()
            if mode not in WORKSPACE_MODES:
                raise ApiError(400, "invalid_mode", f"Invalid workspace_access '{mode}' for '{aid}'")
            if not conn.execute("SELECT 1 FROM agents WHERE agent_id = ? AND kind != 'system'", (aid,)).fetchone():
                raise ApiError(400, "unknown_agent", f"Unknown agent in workspace_auth: {aid}")
            if kind != "workspace":
                clean_auth[aid] = "chat_only"
            else:
                arow = conn.execute("SELECT is_cloud FROM agents WHERE agent_id = ?", (aid,)).fetchone()
                if arow and int(arow["is_cloud"] or 0) == 1:
                    clean_auth[aid] = "chat_only"
                else:
                    clean_auth[aid] = min_workspace_mode(mode, host_max)
        return clean_team, clean_auth

    def _project_to_dict(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        now: float,
    ) -> dict[str, Any]:
        pid = str(row["project_id"])
        kind = str(row["kind"])
        host_id = row["host_id"] or ""
        mrows = conn.execute(
            "SELECT agent_id, in_default_team, workspace_access FROM project_members WHERE project_id = ? ORDER BY agent_id ASC",
            (pid,),
        ).fetchall()
        team = [str(m["agent_id"]) for m in mrows if int(m["in_default_team"] or 0) == 1]
        auth = {str(m["agent_id"]): str(m["workspace_access"]) for m in mrows}
        available = True
        host_online = True
        max_mode = "chat_only"
        indicators: list[str] = []
        if kind == "workspace":
            hrow = conn.execute("SELECT max_mode, last_seen_at FROM hosts WHERE host_id = ?", (host_id,)).fetchone()
            wrow = conn.execute(
                "SELECT indicators_json, available, max_mode FROM host_workspaces WHERE host_id = ? AND slug = ?",
                (host_id, pid),
            ).fetchone()
            host_online = bool(hrow and self._host_online(hrow["last_seen_at"], now))
            if wrow:
                indicators = json.loads(wrow["indicators_json"] or "[]")
                max_mode = str(wrow["max_mode"])
                available = bool(wrow["available"]) and host_online
            else:
                available = False
                max_mode = str(hrow["max_mode"]) if hrow else "read_only"
        eff_auth = {
            aid: (min_workspace_mode(mode, max_mode) if (kind == "workspace" and available) else "chat_only")
            for aid, mode in auth.items()
        }
        chat_count = conn.execute(
            "SELECT count(*) FROM chats WHERE project_id = ? AND deleted = 0", (pid,)
        ).fetchone()[0]
        return {
            "project_id": pid,
            "slug": pid,
            "title": str(row["title"] or pid),
            "host_id": host_id or None,
            "kind": kind,
            "archived": bool(row["archived"]),
            "default_team": team,
            "workspace_auth": auth,
            "effective_workspace_auth": eff_auth,
            "auth_epoch": int(row["auth_epoch"] or 1),
            "available": available,
            "host_online": host_online,
            "max_mode": max_mode,
            "indicators": indicators,
            "chat_count": int(chat_count),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    def register_project(self, payload: dict[str, Any]) -> dict[str, Any]:
        kind = str(payload.get("kind") or "workspace")
        if kind not in PROJECT_KINDS:
            raise ApiError(400, "invalid_kind", f"Invalid project kind: {kind}")
        now = time.time()
        published: list[dict[str, Any]] = []
        with self.store.write_tx() as conn:
            if kind == "workspace":
                raw_id = payload.get("project_id") or payload.get("slug") or ""
                pid = validate_slug(str(raw_id))
                req_host = payload.get("host_id") or payload.get("host")
                if req_host:
                    req_host = validate_slug(str(req_host))
                    wrow = conn.execute(
                        "SELECT * FROM host_workspaces WHERE host_id = ? AND slug = ?",
                        (req_host, pid),
                    ).fetchone()
                else:
                    wrows = conn.execute(
                        "SELECT * FROM host_workspaces WHERE slug = ?", (pid,)
                    ).fetchall()
                    if len(wrows) > 1:
                        raise ApiError(400, "ambiguous_host", "Multiple hosts advertise this slug; specify host_id")
                    wrow = wrows[0] if wrows else None
                if not wrow:
                    raise ApiError(400, "workspace_not_found", "Workspace slug not discovered by any host")
                host_id: str | None = str(wrow["host_id"])
                host_max = str(wrow["max_mode"])
                title = clean_title(str(payload.get("title") or wrow["name"] or pid)) or pid
                team = list(payload.get("default_team") or [])
                raw_auth = payload.get("workspace_auth")
                if raw_auth is None:
                    default_mode = "read_only" if WORKSPACE_RANK.get(host_max, 0) >= WORKSPACE_RANK["read_only"] else "chat_only"
                    raw_auth = {a: default_mode for a in team}
            else:
                title = clean_title(str(payload.get("title") or payload.get("slug") or payload.get("project_id") or ""))
                if not title:
                    raise ApiError(400, "invalid_title", "title is required")
                raw_id = payload.get("project_id") or payload.get("slug")
                pid = validate_slug(str(raw_id)) if raw_id else slug_from_title(title)
                host_id = None
                host_max = "chat_only"
                team = list(payload.get("default_team") or [])
                raw_auth = dict(payload.get("workspace_auth") or {})
            clean_team, clean_auth = self._validate_team_and_auth(conn, team, raw_auth, kind, host_max)
            existing = conn.execute(
                "SELECT removed, auth_epoch FROM projects WHERE project_id = ?", (pid,)
            ).fetchone()
            if existing and int(existing["removed"] or 0) == 0:
                raise ApiError(409, "project_exists", f"Project already registered: {pid}")
            if existing:
                next_epoch = int(existing["auth_epoch"] or 1) + 1
                conn.execute(
                    """UPDATE projects
                       SET title = ?, host_id = ?, kind = ?, archived = 0, removed = 0,
                           auth_epoch = ?, updated_at = ?
                       WHERE project_id = ?""",
                    (title, host_id, kind, next_epoch, now, pid),
                )
                conn.execute("DELETE FROM project_members WHERE project_id = ?", (pid,))
            else:
                conn.execute(
                    """INSERT INTO projects
                       (project_id, title, host_id, kind, archived, removed, auth_epoch, created_at, updated_at)
                       VALUES (?, ?, ?, ?, 0, 0, 1, ?, ?)""",
                    (pid, title, host_id, kind, now, now),
                )
            all_agents = set(clean_team) | set(clean_auth.keys())
            for aid in sorted(all_agents):
                conn.execute(
                    """INSERT INTO project_members(project_id, agent_id, in_default_team, workspace_access, updated_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (pid, aid, 1 if aid in clean_team else 0, clean_auth.get(aid, "chat_only"), now),
                )
            published.append(
                record_event(
                    conn,
                    "project.registered",
                    visibility="project",
                    project_id=pid,
                    actor_id="deepak",
                    payload={"project_id": pid, "kind": kind},
                    created_at=now,
                )
            )
            row = conn.execute("SELECT * FROM projects WHERE project_id = ?", (pid,)).fetchone()
            res = self._project_to_dict(conn, row, now)
        self.events.publish_many(published)
        return res

    def update_project(self, project_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        pid = validate_slug(project_id)
        now = time.time()
        published: list[dict[str, Any]] = []
        with self.store.write_tx() as conn:
            row = conn.execute(
                "SELECT * FROM projects WHERE project_id = ? AND removed = 0", (pid,)
            ).fetchone()
            if not row:
                raise ApiError(404, "project_not_found", f"Project not found: {pid}")
            mrows = conn.execute(
                "SELECT agent_id, in_default_team, workspace_access FROM project_members WHERE project_id = ?",
                (pid,),
            ).fetchall()
            old_team = [str(m["agent_id"]) for m in mrows if int(m["in_default_team"] or 0) == 1]
            old_auth = {str(m["agent_id"]): str(m["workspace_access"]) for m in mrows}
            host_max = "chat_only"
            available = True
            if row["kind"] == "workspace":
                wrow = conn.execute(
                    "SELECT max_mode, available FROM host_workspaces WHERE host_id = ? AND slug = ?",
                    (row["host_id"], pid),
                ).fetchone()
                if wrow:
                    host_max = str(wrow["max_mode"])
                    available = bool(wrow["available"])
                else:
                    hrow = conn.execute("SELECT max_mode FROM hosts WHERE host_id = ?", (row["host_id"],)).fetchone()
                    host_max = str(hrow["max_mode"]) if hrow else "read_only"
                    available = False
            title = clean_title(patch["title"]) if patch.get("title") is not None else str(row["title"])
            if not title:
                raise ApiError(400, "invalid_title", "title cannot be empty")
            archived = (1 if patch["archived"] else 0) if patch.get("archived") is not None else int(row["archived"])
            team_input = list(patch["default_team"]) if patch.get("default_team") is not None else old_team
            if patch.get("workspace_auth") is not None:
                clean_team, clean_auth = self._validate_team_and_auth(
                    conn, team_input, dict(patch["workspace_auth"]), str(row["kind"]), host_max
                )
            else:
                clean_team, _ = self._validate_team_and_auth(
                    conn, team_input, {}, str(row["kind"]), host_max
                )
                clean_auth = dict(old_auth)
            auth_changed = clean_auth != old_auth
            next_epoch = int(row["auth_epoch"] or 1) + (1 if auth_changed else 0)
            conn.execute(
                "UPDATE projects SET title = ?, archived = ?, auth_epoch = ?, updated_at = ? WHERE project_id = ?",
                (title, archived, next_epoch, now, pid),
            )
            conn.execute("DELETE FROM project_members WHERE project_id = ?", (pid,))
            for aid in sorted(set(clean_team) | set(clean_auth.keys())):
                conn.execute(
                    """INSERT INTO project_members(project_id, agent_id, in_default_team, workspace_access, updated_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (pid, aid, 1 if aid in clean_team else 0, clean_auth.get(aid, "chat_only"), now),
                )
            if auth_changed:
                eff_modes = {
                    aid: (min_workspace_mode(mode, host_max) if (row["kind"] == "workspace" and available) else "chat_only")
                    for aid, mode in clean_auth.items()
                }
                published.extend(
                    enforce_project_downgrades(conn, pid, eff_modes, now, reason="Workspace access revoked")
                )
            if patch.get("default_team") is not None:
                published.extend(
                    revoke_ineligible_project_jobs(conn, pid, now, reason="Removed from project team")
                )
            published.append(
                record_event(
                    conn,
                    "project.updated",
                    visibility="project",
                    project_id=pid,
                    actor_id="deepak",
                    payload={"project_id": pid, "auth_epoch": next_epoch},
                    created_at=now,
                )
            )
            updated = conn.execute("SELECT * FROM projects WHERE project_id = ?", (pid,)).fetchone()
            res = self._project_to_dict(conn, updated, now)
        self.events.publish_many(published)
        return res

    def remove_project(self, project_id: str) -> dict[str, Any]:
        pid = validate_slug(project_id)
        now = time.time()
        published: list[dict[str, Any]] = []
        with self.store.write_tx() as conn:
            row = conn.execute(
                "SELECT project_id FROM projects WHERE project_id = ? AND removed = 0", (pid,)
            ).fetchone()
            if not row:
                raise ApiError(404, "project_not_found", f"Project not found: {pid}")
            conn.execute(
                """UPDATE projects
                   SET removed = 1, archived = 1, auth_epoch = auth_epoch + 1, updated_at = ?
                   WHERE project_id = ?""",
                (now, pid),
            )
            conn.execute("DELETE FROM project_members WHERE project_id = ?", (pid,))
            published.extend(
                revoke_ineligible_project_jobs(conn, pid, now, reason="Project removed from Agent Hub")
            )
            published.append(
                record_event(
                    conn,
                    "project.removed",
                    visibility="project",
                    project_id=pid,
                    actor_id="deepak",
                    payload={"project_id": pid},
                    created_at=now,
                )
            )
        self.events.publish_many(published)
        return {"ok": True, "project_id": pid}

    def agent_has_project_access(
        self,
        conn: sqlite3.Connection,
        agent_id: str,
        project_id: str,
    ) -> bool:
        prow = conn.execute(
            "SELECT removed FROM projects WHERE project_id = ?", (project_id,)
        ).fetchone()
        if not prow or int(prow["removed"] or 0) == 1:
            return False
        in_team = conn.execute(
            "SELECT 1 FROM project_members WHERE project_id = ? AND agent_id = ? AND in_default_team = 1",
            (project_id, agent_id),
        ).fetchone()
        if in_team:
            return True
        chats = conn.execute(
            "SELECT * FROM chats WHERE project_id = ? AND deleted = 0", (project_id,)
        ).fetchall()
        for c in chats:
            if agent_id in effective_members_for_chat(conn, c):
                return True
        return False

    def list_projects_for(
        self,
        principal: AuthPrincipal,
        *,
        include_archived: bool = False,
    ) -> list[dict[str, Any]]:
        now = time.time()
        with self.store.read_conn() as conn:
            where = "removed = 0" if include_archived else "removed = 0 AND archived = 0"
            rows = conn.execute(f"SELECT * FROM projects WHERE {where} ORDER BY project_id ASC").fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                pid = str(r["project_id"])
                if not principal.is_owner:
                    aid = principal.agent_id or ""
                    if not aid or not self.agent_has_project_access(conn, aid, pid):
                        continue
                out.append(self._project_to_dict(conn, r, now))
            return out

    def get_project_for(self, principal: AuthPrincipal, project_id: str) -> dict[str, Any]:
        pid = validate_slug(project_id)
        now = time.time()
        with self.store.read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM projects WHERE project_id = ? AND removed = 0", (pid,)
            ).fetchone()
            if not principal.is_owner:
                aid = principal.agent_id or ""
                if not row or not aid or not self.agent_has_project_access(conn, aid, pid):
                    raise ApiError(403, "forbidden", "Not authorized to access this project")
            if not row:
                raise ApiError(404, "project_not_found", f"Project not found: {pid}")
            return self._project_to_dict(conn, row, now)
