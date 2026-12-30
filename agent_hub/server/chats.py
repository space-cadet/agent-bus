"""Global chats, least-privilege reads, FTS5 search, context resets, and advisory locks."""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from agent_hub.server.auth import AuthPrincipal
from agent_hub.server.errors import ApiError
from agent_hub.server.events import EventHub, record_event
from agent_hub.server.projects import (
    clean_title,
    effective_members_for_chat,
    enforce_project_downgrades,
    enqueue_workspace_cap,
    min_workspace_mode,
    validate_slug,
)
from agent_hub.server.store import OWNER_PRINCIPAL_ID, HubStore
from agent_hub.ulid import new_ulid

MEMBERSHIP_MODES = ("inherit", "custom", "all")
AUTONOMY_MODES = ("auto", "ask", "manual")
CHAT_STATUSES = ("open", "resolved", "parked")


def sanitize_fts_query(raw: str) -> str:
    tokens = [tok.strip() for tok in str(raw or "").replace('"', " ").split() if tok.strip()]
    if not tokens:
        return ""
    return " ".join('"' + t.replace('"', "") + '"' for t in tokens[:16])


class ChatService:
    def __init__(
        self,
        store: HubStore,
        events: EventHub,
        *,
        max_a2a_hops_default: int = 6,
    ) -> None:
        self.store = store
        self.events = events
        self.max_a2a_hops_default = max_a2a_hops_default

    @staticmethod
    def _chat_to_dict(
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        *,
        principal: AuthPrincipal | None = None,
    ) -> dict[str, Any]:
        cid = str(row["chat_id"])
        members = sorted(effective_members_for_chat(conn, row))
        epochs = {
            str(mr["agent_id"]): int(mr["session_epoch"] or 0)
            for mr in conn.execute(
                "SELECT agent_id, session_epoch FROM chat_members WHERE chat_id = ?", (cid,)
            ).fetchall()
        }
        custom_participants = [
            str(mr["agent_id"])
            for mr in conn.execute(
                "SELECT agent_id FROM chat_members WHERE chat_id = ? AND is_member = 1 ORDER BY agent_id ASC",
                (cid,),
            ).fetchall()
        ]
        last_read_seq = 0
        if principal is not None:
            cursor_pid = OWNER_PRINCIPAL_ID if principal.is_owner else principal.principal_id
            rc = conn.execute(
                "SELECT last_read_seq FROM read_cursors WHERE principal_id = ? AND chat_id = ?",
                (cursor_pid, cid),
            ).fetchone()
            if rc:
                last_read_seq = int(rc["last_read_seq"] or 0)
        last_seq = int(row["last_seq"] or 0)
        return {
            "chat_id": cid,
            "project_id": row["project_id"],
            "slug": row["slug"],
            "title": str(row["title"] or row["slug"] or cid),
            "membership_mode": str(row["membership_mode"]),
            "participants": custom_participants if row["membership_mode"] == "custom" else members,
            "effective_members": members,
            "session_epochs": epochs,
            "autonomy": str(row["autonomy"]),
            "human_broadcast": bool(row["human_broadcast"]),
            "max_a2a_hops": int(row["max_a2a_hops"]),
            "status": str(row["status"]),
            "pinned": bool(row["pinned"]),
            "archived": bool(row["archived"]),
            "last_seq": last_seq,
            "last_read_seq": last_read_seq,
            "unread_count": max(0, last_seq - last_read_seq),
            "last_message_at": float(row["last_message_at"]) if row["last_message_at"] is not None else None,
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    @staticmethod
    def message_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "message_id": str(row["message_id"]),
            "chat_id": str(row["chat_id"]),
            "seq": int(row["seq"]),
            "sender_id": str(row["sender_id"]),
            "kind": str(row["kind"]),
            "subject": str(row["subject"] or ""),
            "reply_to_message_id": row["reply_to_message_id"],
            "recipients": json.loads(row["recipients_json"] or "[]"),
            "mentions": json.loads(row["mentions_json"] or "[]"),
            "body": str(row["body"]),
            "refs": json.loads(row["refs_json"] or "[]"),
            "meta": json.loads(row["meta_json"] or "{}"),
            "created_at": float(row["created_at"]),
        }

    @staticmethod
    def can_access_chat(conn: sqlite3.Connection, principal: AuthPrincipal, chat_row: sqlite3.Row) -> bool:
        if principal.is_owner:
            return True
        aid = principal.agent_id or ""
        if not aid:
            return False
        return aid in effective_members_for_chat(conn, chat_row)

    @staticmethod
    def _validate_participants(conn: sqlite3.Connection, participants: list[str]) -> list[str]:
        clean: list[str] = []
        seen: set[str] = set()
        for raw in participants:
            aid = str(raw or "").strip().lower()
            if not aid or aid in seen:
                continue
            if not conn.execute(
                "SELECT 1 FROM agents WHERE agent_id = ? AND kind = 'agent'", (aid,)
            ).fetchone():
                raise ApiError(400, "unknown_agent", f"Unknown agent participant: {aid}")
            seen.add(aid)
            clean.append(aid)
        return clean

    def create_chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        project_id = payload.get("project_id")
        if project_id is not None and str(project_id).strip():
            project_id = validate_slug(str(project_id))
        else:
            project_id = None
        slug = validate_slug(str(payload["slug"])) if payload.get("slug") else None
        title = clean_title(str(payload.get("title") or slug or ""))
        mode = str(payload.get("membership_mode") or ("inherit" if project_id else "custom"))
        if mode not in MEMBERSHIP_MODES:
            raise ApiError(400, "invalid_membership_mode", f"Invalid membership_mode: {mode}")
        autonomy = str(payload.get("autonomy") or "auto")
        if autonomy not in AUTONOMY_MODES:
            raise ApiError(400, "invalid_autonomy", f"Invalid autonomy: {autonomy}")
        human_broadcast = 1 if payload.get("human_broadcast", True) else 0
        max_hops = max(0, min(50, int(payload.get("max_a2a_hops", self.max_a2a_hops_default))))
        chat_id = new_ulid()
        now = time.time()
        published: list[dict[str, Any]] = []
        with self.store.write_tx() as conn:
            if project_id:
                prow = conn.execute(
                    "SELECT project_id FROM projects WHERE project_id = ? AND removed = 0",
                    (project_id,),
                ).fetchone()
                if not prow:
                    raise ApiError(404, "project_not_found", f"Project not found: {project_id}")
            if project_id and slug:
                dup = conn.execute(
                    "SELECT chat_id FROM chats WHERE project_id = ? AND slug = ?",
                    (project_id, slug),
                ).fetchone()
                if dup:
                    raise ApiError(409, "chat_exists", f"Chat slug '{slug}' already exists in '{project_id}'")
            conn.execute(
                """INSERT INTO chats
                   (chat_id, project_id, slug, title, membership_mode, autonomy,
                    human_broadcast, max_a2a_hops, status, pinned, archived, deleted,
                    last_seq, last_message_at, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', 0, 0, 0, 0, NULL, ?, ?)""",
                (chat_id, project_id, slug, title, mode, autonomy, human_broadcast, max_hops, now, now),
            )
            if payload.get("participants") is not None:
                parts = self._validate_participants(conn, list(payload["participants"]))
                for aid in parts:
                    conn.execute(
                        """INSERT INTO chat_members(chat_id, agent_id, is_member, session_epoch, updated_at)
                           VALUES (?, ?, 1, 0, ?)""",
                        (chat_id, aid, now),
                    )
            published.append(
                record_event(
                    conn,
                    "chat.created",
                    visibility="chat",
                    project_id=project_id,
                    chat_id=chat_id,
                    actor_id="deepak",
                    payload={"chat_id": chat_id, "project_id": project_id, "title": title},
                    created_at=now,
                )
            )
            row = conn.execute("SELECT * FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
            res = self._chat_to_dict(conn, row)
        self.events.publish_many(published)
        return res

    def list_chats_for(
        self,
        principal: AuthPrincipal,
        *,
        project_id: str | None = None,
        standalone_only: bool = False,
        include_archived: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses = ["deleted = 0"]
        params: list[Any] = []
        if standalone_only:
            clauses.append("project_id IS NULL")
        elif project_id:
            clauses.append("project_id = ?")
            params.append(validate_slug(project_id))
        if not include_archived:
            clauses.append("archived = 0")
        sql = f"""SELECT * FROM chats
                  WHERE {' AND '.join(clauses)}
                  ORDER BY pinned DESC, COALESCE(last_message_at, created_at) DESC, chat_id DESC"""
        out: list[dict[str, Any]] = []
        with self.store.read_conn() as conn:
            for row in conn.execute(sql, params).fetchall():
                if not self.can_access_chat(conn, principal, row):
                    continue
                out.append(self._chat_to_dict(conn, row, principal=principal))
                if len(out) >= max(1, min(500, limit)):
                    break
        return out

    def get_chat_for(self, principal: AuthPrincipal, chat_id: str) -> dict[str, Any]:
        with self.store.read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM chats WHERE chat_id = ? AND deleted = 0", (chat_id,)
            ).fetchone()
            if not principal.is_owner:
                if not row or not self.can_access_chat(conn, principal, row):
                    raise ApiError(403, "forbidden", "Not authorized to access this chat")
            if not row:
                raise ApiError(404, "chat_not_found", f"Chat not found: {chat_id}")
            return self._chat_to_dict(conn, row, principal=principal)

    def _revoke_chat_jobs(
        self,
        conn: sqlite3.Connection,
        chat_id: str,
        project_id: str | None,
        now: float,
        *,
        only_non_members: bool = False,
        reason: str = "Chat membership or autonomy changed",
    ) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        crow = conn.execute("SELECT * FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
        members = effective_members_for_chat(conn, crow) if (crow and int(crow["deleted"] or 0) == 0) else set()
        rows = conn.execute(
            """SELECT job_id, agent_id, worker_id FROM jobs
               WHERE chat_id = ? AND state IN ('queued', 'deferred', 'claimed', 'running')
                 AND cancel_requested = 0""",
            (chat_id,),
        ).fetchall()
        for r in rows:
            if only_non_members and str(r["agent_id"]) in members:
                continue
            conn.execute(
                """UPDATE jobs
                   SET state = 'cancelled', cancel_requested = 1, cancel_reason = ?,
                       cancel_notified = 0, error_class = 'revoked', error_code = 'chat_revoked',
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
                    chat_id=chat_id,
                    actor_id="system",
                    payload={"job_id": r["job_id"], "agent_id": r["agent_id"], "worker_id": r["worker_id"], "reason": reason},
                    created_at=now,
                )
            )
        return events

    def update_chat(self, chat_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        published: list[dict[str, Any]] = []
        with self.store.write_tx() as conn:
            row = conn.execute(
                "SELECT * FROM chats WHERE chat_id = ? AND deleted = 0", (chat_id,)
            ).fetchone()
            if not row:
                raise ApiError(404, "chat_not_found", f"Chat not found: {chat_id}")
            old_project = row["project_id"]
            new_project = old_project
            project_changed = False
            if "project_id" in patch:
                raw_pid = patch["project_id"]
                new_project = validate_slug(str(raw_pid)) if raw_pid else None
                if new_project:
                    prow = conn.execute(
                        "SELECT project_id FROM projects WHERE project_id = ? AND removed = 0",
                        (new_project,),
                    ).fetchone()
                    if not prow:
                        raise ApiError(404, "project_not_found", f"Project not found: {new_project}")
                project_changed = new_project != old_project

            title = clean_title(str(patch["title"])) if patch.get("title") is not None else str(row["title"])
            mode = str(patch["membership_mode"]) if patch.get("membership_mode") is not None else str(row["membership_mode"])
            if mode not in MEMBERSHIP_MODES:
                raise ApiError(400, "invalid_membership_mode", f"Invalid membership_mode: {mode}")
            autonomy = str(patch["autonomy"]) if patch.get("autonomy") is not None else str(row["autonomy"])
            if autonomy not in AUTONOMY_MODES:
                raise ApiError(400, "invalid_autonomy", f"Invalid autonomy: {autonomy}")
            human_broadcast = (1 if patch["human_broadcast"] else 0) if patch.get("human_broadcast") is not None else int(row["human_broadcast"])
            max_hops = max(0, min(50, int(patch["max_a2a_hops"]))) if patch.get("max_a2a_hops") is not None else int(row["max_a2a_hops"])
            status = str(patch["status"]) if patch.get("status") is not None else str(row["status"])
            if status not in CHAT_STATUSES:
                raise ApiError(400, "invalid_status", f"Invalid chat status: {status}")
            pinned = (1 if patch["pinned"] else 0) if patch.get("pinned") is not None else int(row["pinned"])
            archived = (1 if patch["archived"] else 0) if patch.get("archived") is not None else int(row["archived"])

            conn.execute(
                """UPDATE chats
                   SET project_id = ?, title = ?, membership_mode = ?, autonomy = ?,
                       human_broadcast = ?, max_a2a_hops = ?, status = ?, pinned = ?,
                       archived = ?, updated_at = ?
                   WHERE chat_id = ?""",
                (new_project, title, mode, autonomy, human_broadcast, max_hops, status, pinned, archived, now, chat_id),
            )
            if patch.get("participants") is not None:
                parts = set(self._validate_participants(conn, list(patch["participants"])))
                conn.execute("UPDATE chat_members SET is_member = 0, updated_at = ? WHERE chat_id = ?", (now, chat_id))
                for aid in parts:
                    conn.execute(
                        """INSERT INTO chat_members(chat_id, agent_id, is_member, session_epoch, updated_at)
                           VALUES (?, ?, 1, 0, ?)
                           ON CONFLICT(chat_id, agent_id) DO UPDATE SET
                             is_member = 1, updated_at = excluded.updated_at""",
                        (chat_id, aid, now),
                    )
            if project_changed:
                conn.execute("UPDATE jobs SET project_id = ?, updated_at = ? WHERE chat_id = ?", (new_project, now, chat_id))
                # Moving a chat resets session_epoch for every member so workers restart in the new workspace.
                updated_row = conn.execute("SELECT * FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
                eff_members = effective_members_for_chat(conn, updated_row)
                for aid in eff_members:
                    conn.execute(
                        """INSERT INTO chat_members(chat_id, agent_id, is_member, session_epoch, updated_at)
                           VALUES (?, ?, ?, 1, ?)
                           ON CONFLICT(chat_id, agent_id) DO UPDATE SET
                             session_epoch = chat_members.session_epoch + 1,
                             updated_at = excluded.updated_at""",
                        (chat_id, aid, 1 if mode == "custom" else 0, now),
                    )
                if new_project:
                    eff_modes = {aid: enqueue_workspace_cap(conn, new_project, aid) for aid in eff_members}
                    published.extend(
                        enforce_project_downgrades(conn, new_project, eff_modes, now, reason="Chat moved to project with lower access")
                    )
                else:
                    # Standalone chat: clamp queued jobs to chat_only and revoke active workspace jobs.
                    for r in conn.execute(
                        """SELECT job_id, worker_id, effective_workspace_access FROM jobs
                           WHERE chat_id = ? AND state IN ('claimed', 'running') AND cancel_requested = 0""",
                        (chat_id,),
                    ).fetchall():
                        if (r["effective_workspace_access"] or "chat_only") != "chat_only":
                            conn.execute(
                                """UPDATE jobs SET state = 'cancelled', cancel_requested = 1,
                                   cancel_reason = 'Chat moved to standalone', error_class = 'revoked',
                                   error_code = 'chat_moved', finished_at = ?, updated_at = ? WHERE job_id = ?""",
                                (now, now, r["job_id"]),
                            )
                    conn.execute(
                        "UPDATE jobs SET workspace_access_cap = 'chat_only', updated_at = ? WHERE chat_id = ? AND state IN ('queued', 'deferred')",
                        (now, chat_id),
                    )

            if autonomy != "auto":
                published.extend(
                    self._revoke_chat_jobs(conn, chat_id, new_project, now, only_non_members=False, reason="Chat autonomy disabled")
                )
            elif "membership_mode" in patch or "participants" in patch or project_changed:
                published.extend(
                    self._revoke_chat_jobs(conn, chat_id, new_project, now, only_non_members=True, reason="Removed from chat")
                )
            published.append(
                record_event(
                    conn,
                    "chat.updated",
                    visibility="chat",
                    project_id=new_project,
                    chat_id=chat_id,
                    actor_id="deepak",
                    payload={"chat_id": chat_id, "project_id": new_project},
                    created_at=now,
                )
            )
            final_row = conn.execute("SELECT * FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
            res = self._chat_to_dict(conn, final_row)
        self.events.publish_many(published)
        return res

    def delete_chat(self, chat_id: str) -> dict[str, Any]:
        now = time.time()
        published: list[dict[str, Any]] = []
        with self.store.write_tx() as conn:
            row = conn.execute(
                "SELECT project_id FROM chats WHERE chat_id = ? AND deleted = 0", (chat_id,)
            ).fetchone()
            if not row:
                raise ApiError(404, "chat_not_found", f"Chat not found: {chat_id}")
            conn.execute("UPDATE chats SET deleted = 1, archived = 1, updated_at = ? WHERE chat_id = ?", (now, chat_id))
            published.extend(self._revoke_chat_jobs(conn, chat_id, row["project_id"], now, reason="Chat deleted"))
            published.append(
                record_event(
                    conn,
                    "chat.deleted",
                    visibility="chat",
                    project_id=row["project_id"],
                    chat_id=chat_id,
                    actor_id="deepak",
                    payload={"chat_id": chat_id},
                    created_at=now,
                )
            )
        self.events.publish_many(published)
        return {"ok": True, "chat_id": chat_id}

    def reset_context(self, chat_id: str, agent_id: str | None = None) -> dict[str, Any]:
        now = time.time()
        published: list[dict[str, Any]] = []
        with self.store.write_tx() as conn:
            row = conn.execute("SELECT * FROM chats WHERE chat_id = ? AND deleted = 0", (chat_id,)).fetchone()
            if not row:
                raise ApiError(404, "chat_not_found", f"Chat not found: {chat_id}")
            targets = [agent_id.strip().lower()] if agent_id else sorted(effective_members_for_chat(conn, row))
            updated_epochs: dict[str, int] = {}
            for aid in targets:
                if not conn.execute("SELECT 1 FROM agents WHERE agent_id = ? AND kind = 'agent'", (aid,)).fetchone():
                    raise ApiError(404, "agent_not_found", f"Unknown agent: {aid}")
                conn.execute(
                    """INSERT INTO chat_members(chat_id, agent_id, is_member, session_epoch, updated_at)
                       VALUES (?, ?, 0, 1, ?)
                       ON CONFLICT(chat_id, agent_id) DO UPDATE SET
                         session_epoch = chat_members.session_epoch + 1,
                         updated_at = excluded.updated_at""",
                    (chat_id, aid, now),
                )
                ep = conn.execute(
                    "SELECT session_epoch FROM chat_members WHERE chat_id = ? AND agent_id = ?",
                    (chat_id, aid),
                ).fetchone()[0]
                updated_epochs[aid] = int(ep)
            published.append(
                record_event(
                    conn,
                    "chat.context_reset",
                    visibility="chat",
                    project_id=row["project_id"],
                    chat_id=chat_id,
                    actor_id="deepak",
                    payload={"chat_id": chat_id, "session_epochs": updated_epochs},
                    created_at=now,
                )
            )
        self.events.publish_many(published)
        return {"ok": True, "chat_id": chat_id, "session_epochs": updated_epochs}

    def list_messages(
        self,
        principal: AuthPrincipal,
        chat_id: str,
        *,
        after_seq: int | None = None,
        before_seq: int | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        capped = max(1, min(500, int(limit)))
        with self.store.read_conn() as conn:
            crow = conn.execute("SELECT * FROM chats WHERE chat_id = ? AND deleted = 0", (chat_id,)).fetchone()
            if not principal.is_owner:
                if not crow or not self.can_access_chat(conn, principal, crow):
                    raise ApiError(403, "forbidden", "Not authorized to read this chat")
            if not crow:
                raise ApiError(404, "chat_not_found", f"Chat not found: {chat_id}")
            clauses = ["chat_id = ?"]
            params: list[Any] = [chat_id]
            if after_seq is not None:
                clauses.append("seq > ?")
                params.append(int(after_seq))
            if before_seq is not None:
                clauses.append("seq < ?")
                params.append(int(before_seq))
            params.append(capped)
            rows = conn.execute(
                f"SELECT * FROM messages WHERE {' AND '.join(clauses)} ORDER BY seq ASC LIMIT ?",
                params,
            ).fetchall()
            return {
                "chat_id": chat_id,
                "last_seq": int(crow["last_seq"] or 0),
                "messages": [self.message_to_dict(r) for r in rows],
            }

    def mark_read(self, principal: AuthPrincipal, chat_id: str, seq: int) -> dict[str, Any]:
        now = time.time()
        with self.store.write_tx() as conn:
            crow = conn.execute("SELECT * FROM chats WHERE chat_id = ? AND deleted = 0", (chat_id,)).fetchone()
            if not principal.is_owner:
                if not crow or not self.can_access_chat(conn, principal, crow):
                    raise ApiError(403, "forbidden", "Not authorized to access this chat")
            if not crow:
                raise ApiError(404, "chat_not_found", f"Chat not found: {chat_id}")
            clamped = max(0, min(int(seq), int(crow["last_seq"] or 0)))
            cursor_pid = OWNER_PRINCIPAL_ID if principal.is_owner else principal.principal_id
            conn.execute(
                """INSERT INTO read_cursors(principal_id, chat_id, last_read_seq, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(principal_id, chat_id) DO UPDATE SET
                     last_read_seq = MAX(read_cursors.last_read_seq, excluded.last_read_seq),
                     updated_at = excluded.updated_at""",
                (cursor_pid, chat_id, clamped, now),
            )
            cur_seq = conn.execute(
                "SELECT last_read_seq FROM read_cursors WHERE principal_id = ? AND chat_id = ?",
                (cursor_pid, chat_id),
            ).fetchone()[0]
        return {"ok": True, "chat_id": chat_id, "last_read_seq": int(cur_seq)}

    def search_messages(
        self,
        principal: AuthPrincipal,
        query: str,
        *,
        project_id: str | None = None,
        chat_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        fts_q = sanitize_fts_query(query)
        if not fts_q:
            return []
        capped = max(1, min(200, int(limit)))
        with self.store.read_conn() as conn:
            clauses = ["c.deleted = 0", "messages_fts MATCH ?"]
            params: list[Any] = [fts_q]
            if project_id:
                clauses.append("c.project_id = ?")
                params.append(validate_slug(project_id))
            if chat_id:
                clauses.append("c.chat_id = ?")
                params.append(chat_id)
            rows = conn.execute(
                f"""SELECT m.*, c.title AS chat_title, c.project_id AS chat_project_id,
                           c.membership_mode, c.deleted, c.chat_id AS c_chat_id
                    FROM messages_fts
                    JOIN messages m ON m.rowid = messages_fts.rowid
                    JOIN chats c ON c.chat_id = m.chat_id
                    WHERE {' AND '.join(clauses)}
                    ORDER BY m.created_at DESC
                    LIMIT ?""",
                [*params, capped * 3],
            ).fetchall()
            out: list[dict[str, Any]] = []
            access_cache: dict[str, bool] = {}
            for r in rows:
                cid = str(r["chat_id"])
                if cid not in access_cache:
                    crow = conn.execute("SELECT * FROM chats WHERE chat_id = ?", (cid,)).fetchone()
                    access_cache[cid] = bool(crow and self.can_access_chat(conn, principal, crow))
                if not access_cache[cid]:
                    continue
                item = self.message_to_dict(r)
                item["chat_title"] = str(r["chat_title"] or cid)
                item["project_id"] = r["chat_project_id"]
                out.append(item)
                if len(out) >= capped:
                    break
            return out

    # -------------------- Advisory project locks --------------------
    def list_locks(self, principal: AuthPrincipal, project_id: str) -> list[dict[str, Any]]:
        pid = validate_slug(project_id)
        now = time.time()
        with self.store.write_tx() as conn:
            if not principal.is_owner:
                aid = principal.agent_id or ""
                allowed = False
                prow = conn.execute("SELECT removed FROM projects WHERE project_id = ?", (pid,)).fetchone()
                if prow and int(prow["removed"] or 0) == 0 and aid:
                    in_team = conn.execute(
                        "SELECT 1 FROM project_members WHERE project_id = ? AND agent_id = ? AND in_default_team = 1",
                        (pid, aid),
                    ).fetchone()
                    if in_team:
                        allowed = True
                    else:
                        for c in conn.execute("SELECT * FROM chats WHERE project_id = ? AND deleted = 0", (pid,)).fetchall():
                            if aid in effective_members_for_chat(conn, c):
                                allowed = True
                                break
                if not allowed:
                    raise ApiError(403, "forbidden", "Not authorized to access project locks")
            conn.execute("DELETE FROM locks WHERE project_id = ? AND expires_at <= ?", (pid, now))
            rows = conn.execute(
                "SELECT * FROM locks WHERE project_id = ? ORDER BY resource ASC", (pid,)
            ).fetchall()
        return [
            {
                "project_id": pid,
                "resource": str(r["resource"]),
                "owner_agent_id": str(r["owner_agent_id"]),
                "reason": str(r["reason"] or ""),
                "acquired_at": float(r["acquired_at"]),
                "expires_at": float(r["expires_at"]),
            }
            for r in rows
        ]

    def claim_lock(
        self,
        principal: AuthPrincipal,
        project_id: str,
        *,
        resource: str,
        reason: str = "",
        ttl_sec: int = 1800,
    ) -> dict[str, Any]:
        pid = validate_slug(project_id)
        res_name = str(resource or "").strip().lstrip("./")
        if not res_name:
            raise ApiError(400, "invalid_resource", "resource is required")
        owner_id = principal.agent_id or "deepak"
        now = time.time()
        exp = now + max(30, min(86400, int(ttl_sec)))
        with self.store.write_tx() as conn:
            prow = conn.execute("SELECT removed FROM projects WHERE project_id = ?", (pid,)).fetchone()
            if not prow or int(prow["removed"] or 0) == 1:
                raise ApiError(404, "project_not_found", f"Project not found: {pid}")
            conn.execute("DELETE FROM locks WHERE project_id = ? AND expires_at <= ?", (pid, now))
            existing = conn.execute(
                "SELECT owner_agent_id, reason, expires_at FROM locks WHERE project_id = ? AND resource = ?",
                (pid, res_name),
            ).fetchone()
            if existing and str(existing["owner_agent_id"]) != owner_id:
                raise ApiError(
                    409,
                    "lock_held",
                    f"Resource '{res_name}' is locked by '{existing['owner_agent_id']}'",
                    {"owner_agent_id": str(existing["owner_agent_id"]), "expires_at": float(existing["expires_at"])},
                )
            conn.execute(
                """INSERT INTO locks(project_id, resource, owner_agent_id, reason, acquired_at, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(project_id, resource) DO UPDATE SET
                     reason = excluded.reason,
                     acquired_at = excluded.acquired_at,
                     expires_at = excluded.expires_at""",
                (pid, res_name, owner_id, reason.strip()[:240], now, exp),
            )
            ev = record_event(
                conn,
                "lock.claimed",
                visibility="project",
                project_id=pid,
                actor_id=owner_id,
                payload={"project_id": pid, "resource": res_name, "owner_agent_id": owner_id},
                created_at=now,
            )
        self.events.publish(ev)
        return {"project_id": pid, "resource": res_name, "owner_agent_id": owner_id, "reason": reason.strip()[:240], "expires_at": exp}

    def release_lock(
        self,
        principal: AuthPrincipal,
        project_id: str,
        resource: str,
        *,
        force: bool = False,
    ) -> dict[str, Any]:
        pid = validate_slug(project_id)
        res_name = str(resource or "").strip().lstrip("./")
        if force and not principal.is_owner:
            raise ApiError(403, "forbidden", "Force unlock requires owner access")
        caller = principal.agent_id or "deepak"
        now = time.time()
        with self.store.write_tx() as conn:
            existing = conn.execute(
                "SELECT owner_agent_id FROM locks WHERE project_id = ? AND resource = ?",
                (pid, res_name),
            ).fetchone()
            if not existing:
                raise ApiError(404, "lock_not_found", f"No active lock on '{res_name}'")
            if str(existing["owner_agent_id"]) != caller and not (force and principal.is_owner):
                raise ApiError(403, "forbidden", f"Lock is owned by '{existing['owner_agent_id']}'")
            conn.execute("DELETE FROM locks WHERE project_id = ? AND resource = ?", (pid, res_name))
            ev = record_event(
                conn,
                "lock.released",
                visibility="project",
                project_id=pid,
                actor_id=caller,
                payload={"project_id": pid, "resource": res_name, "force": force},
                created_at=now,
            )
        self.events.publish(ev)
        return {"ok": True, "project_id": pid, "resource": res_name}
