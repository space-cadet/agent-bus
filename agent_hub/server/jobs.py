"""Resilient job lifecycle: claiming, lease renewal, error-class recovery, cancel, retry, and sweeper."""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from typing import Any

from agent_hub.server.auth import AuthPrincipal
from agent_hub.server.config import ServerConfig
from agent_hub.server.errors import ApiError
from agent_hub.server.events import EventHub, record_event
from agent_hub.server.projects import (
    effective_members_for_chat,
    effective_workspace_access,
    enqueue_workspace_cap,
    min_workspace_mode,
)
from agent_hub.server.router import post_system_event
from agent_hub.server.store import OWNER_AGENT_ID, HubStore
from agent_hub.ulid import new_ulid

ERROR_CLASSES = (
    "transient",
    "rate_limited",
    "auth_required",
    "workspace_unavailable",
    "revoked",
    "timeout",
    "cancelled",
    "skipped",
    "internal",
)
RETRYABLE_STATES = {"failed", "timed_out", "cancelled", "deferred", "skipped"}
ACTIVE_JOB_STATES = ("claimed", "running")
OPEN_JOB_STATES = ("queued", "deferred", "claimed", "running")


class JobService:
    def __init__(self, store: HubStore, config: ServerConfig, events: EventHub) -> None:
        self.store = store
        self.config = config
        self.events = events

    @staticmethod
    def _job_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "job_id": str(row["job_id"]),
            "chat_id": str(row["chat_id"]),
            "project_id": row["project_id"],
            "message_id": str(row["message_id"]),
            "agent_id": str(row["agent_id"]),
            "sender_id": str(row["sender_id"]),
            "state": str(row["state"]),
            "worker_id": row["worker_id"],
            "lease_expires_at": float(row["lease_expires_at"]) if row["lease_expires_at"] is not None else None,
            "queue_expires_at": float(row["queue_expires_at"]),
            "run_timeout_sec": int(row["run_timeout_sec"]),
            "started_at": float(row["started_at"]) if row["started_at"] is not None else None,
            "finished_at": float(row["finished_at"]) if row["finished_at"] is not None else None,
            "retry_after": float(row["retry_after"]) if row["retry_after"] is not None else None,
            "attempt": int(row["attempt"] or 0),
            "max_attempts": int(row["max_attempts"] or 3),
            "hops": int(row["hops"] or 0),
            "workspace_access_cap": str(row["workspace_access_cap"]),
            "effective_workspace_access": row["effective_workspace_access"],
            "auth_epoch": int(row["auth_epoch"] or 1),
            "session_epoch": int(row["session_epoch"] or 0),
            "progress_note": str(row["progress_note"] or ""),
            "result_message_id": row["result_message_id"],
            "retry_of_job_id": row["retry_of_job_id"],
            "error_class": str(row["error_class"] or ""),
            "error_code": str(row["error_code"] or ""),
            "error_message": str(row["error_message"] or ""),
            "cancel_requested": bool(row["cancel_requested"]),
            "cancel_reason": str(row["cancel_reason"] or ""),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    def list_jobs_for(
        self,
        principal: AuthPrincipal,
        *,
        chat_id: str | None = None,
        project_id: str | None = None,
        agent_id: str | None = None,
        state: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if not principal.is_owner:
            bound_agent = principal.agent_id or ""
            if not bound_agent:
                return []
            clauses.append("agent_id = ?")
            params.append(bound_agent)
        elif agent_id:
            clauses.append("agent_id = ?")
            params.append(agent_id.strip().lower())
        if chat_id:
            clauses.append("chat_id = ?")
            params.append(chat_id)
        if project_id:
            clauses.append("project_id = ?")
            params.append(project_id)
        if state:
            clauses.append("state = ?")
            params.append(state)
        params.append(max(1, min(500, int(limit))))
        with self.store.read_conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM jobs WHERE {' AND '.join(clauses)} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._job_to_dict(r) for r in rows]

    def get_job_for(self, principal: AuthPrincipal, job_id: str) -> dict[str, Any]:
        with self.store.read_conn() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not principal.is_owner:
                if not row or str(row["agent_id"]) != (principal.agent_id or ""):
                    raise ApiError(403, "forbidden", "Not authorized to inspect this job")
            if not row:
                raise ApiError(404, "job_not_found", f"Job not found: {job_id}")
            return self._job_to_dict(row)

    def _release_worker(self, conn: sqlite3.Connection, worker_id: str | None, job_id: str, now: float, *, new_state: str = "idle") -> None:
        if not worker_id:
            return
        conn.execute(
            """UPDATE workers
               SET active_job_id = CASE WHEN active_job_id = ? THEN NULL ELSE active_job_id END,
                   state = CASE WHEN active_job_id = ? AND state = 'busy' THEN ? ELSE state END,
                   updated_at = ?
               WHERE worker_id = ?""",
            (job_id, job_id, new_state, now, worker_id),
        )

    def claim_next_job(self, worker_id: str, *, now: float | None = None) -> dict[str, Any] | None:
        ts = time.time() if now is None else float(now)
        published: list[dict[str, Any]] = []
        claimed_payload: dict[str, Any] | None = None
        with self.store.write_tx() as conn:
            wrow = conn.execute("SELECT * FROM workers WHERE worker_id = ?", (worker_id,)).fetchone()
            if not wrow:
                raise ApiError(404, "worker_not_found", f"Worker not found: {worker_id}")
            if int(wrow["auth_required"] or 0) == 1 or wrow["state"] == "auth_required":
                return None
            # Reject double-claim while worker holds an active unexpired job
            if wrow["active_job_id"]:
                active = conn.execute(
                    "SELECT state, lease_expires_at FROM jobs WHERE job_id = ?",
                    (wrow["active_job_id"],),
                ).fetchone()
                if active and active["state"] in ACTIVE_JOB_STATES and float(active["lease_expires_at"] or 0) > ts:
                    return None

            agent_id = str(wrow["agent_id"])
            host_id = wrow["host_id"]
            subscribed = set(json.loads(wrow["projects_json"] or '["*"]'))
            allow_wildcard = "*" in subscribed

            # Busy chats for this agent & active single-writer projects
            busy_chats = {
                str(r["chat_id"])
                for r in conn.execute(
                    """SELECT DISTINCT chat_id FROM jobs
                       WHERE agent_id = ? AND state IN ('claimed', 'running')
                         AND cancel_requested = 0 AND lease_expires_at > ?""",
                    (agent_id, ts),
                ).fetchall()
            }
            active_writers = {
                str(r["project_id"])
                for r in conn.execute(
                    """SELECT DISTINCT project_id FROM jobs
                       WHERE project_id IS NOT NULL
                         AND effective_workspace_access = 'read_write'
                         AND state IN ('claimed', 'running')
                         AND cancel_requested = 0 AND lease_expires_at > ?""",
                    (ts,),
                ).fetchall()
            }

            candidates = conn.execute(
                """SELECT * FROM jobs
                   WHERE agent_id = ?
                     AND cancel_requested = 0
                     AND queue_expires_at > ?
                     AND (state = 'queued' OR (state = 'deferred' AND (retry_after IS NULL OR retry_after <= ?)))
                   ORDER BY CASE WHEN sender_id = ? THEN 0 ELSE 1 END ASC, created_at ASC""",
                (agent_id, ts, ts, OWNER_AGENT_ID),
            ).fetchall()

            for job in candidates:
                cid = str(job["chat_id"])
                pid = job["project_id"]
                if cid in busy_chats:
                    continue
                if pid and not allow_wildcard and pid not in subscribed:
                    continue
                if not pid and not allow_wildcard and "standalone" not in subscribed:
                    continue
                crow = conn.execute("SELECT * FROM chats WHERE chat_id = ? AND deleted = 0", (cid,)).fetchone()
                if not crow or str(crow["autonomy"]) != "auto":
                    continue
                if agent_id not in effective_members_for_chat(conn, crow):
                    continue
                # Burst rate limit for non-human senders (>12 jobs in 60s in same chat)
                if str(job["sender_id"]) != OWNER_AGENT_ID:
                    recent_cnt = conn.execute(
                        """SELECT count(*) FROM jobs
                           WHERE chat_id = ? AND sender_id != ? AND started_at IS NOT NULL AND started_at >= ?""",
                        (cid, OWNER_AGENT_ID, ts - 60.0),
                    ).fetchone()[0]
                    if int(recent_cnt) >= 12:
                        continue
                eff_ws, auth_epoch = effective_workspace_access(conn, pid, agent_id, host_id)
                eff_ws = min_workspace_mode(eff_ws, str(job["workspace_access_cap"] or "chat_only"))
                # Single-writer project-wide serialization for read_write jobs
                if pid and eff_ws == "read_write" and pid in active_writers:
                    continue

                srow = conn.execute(
                    "SELECT session_epoch FROM chat_members WHERE chat_id = ? AND agent_id = ?",
                    (cid, agent_id),
                ).fetchone()
                sess_epoch = int(srow["session_epoch"] or 0) if srow else int(job["session_epoch"] or 0)
                lease_token = secrets.token_urlsafe(24)
                lease_exp = ts + self.config.lease_ttl_sec
                new_attempt = int(job["attempt"] or 0) + 1
                run_timeout = (
                    int(self.config.read_write_timeout_sec)
                    if eff_ws == "read_write"
                    else int(self.config.chat_read_timeout_sec)
                )
                conn.execute(
                    """UPDATE jobs
                       SET state = 'claimed', worker_id = ?, lease_token = ?, lease_expires_at = ?,
                           attempt = ?, effective_workspace_access = ?, auth_epoch = ?,
                           session_epoch = ?, run_timeout_sec = ?, updated_at = ?
                       WHERE job_id = ?""",
                    (worker_id, lease_token, lease_exp, new_attempt, eff_ws, auth_epoch, sess_epoch, run_timeout, ts, job["job_id"]),
                )
                conn.execute(
                    """UPDATE workers
                       SET state = 'busy', active_job_id = ?, last_heartbeat_at = ?, updated_at = ?
                       WHERE worker_id = ?""",
                    (job["job_id"], ts, ts, worker_id),
                )
                msg = conn.execute(
                    "SELECT * FROM messages WHERE message_id = ?", (job["message_id"],)
                ).fetchone()
                published.append(
                    record_event(
                        conn,
                        "job.updated",
                        visibility="chat",
                        project_id=pid,
                        chat_id=cid,
                        actor_id=worker_id,
                        payload={"job_id": job["job_id"], "state": "claimed", "worker_id": worker_id},
                        created_at=ts,
                    )
                )
                claimed_payload = {
                    "job_id": str(job["job_id"]),
                    "lease_token": lease_token,
                    "lease_expires_at": lease_exp,
                    "chat_id": cid,
                    "chat_slug": crow["slug"],
                    "chat_title": str(crow["title"] or crow["slug"] or cid),
                    "project_id": pid,
                    "message_id": str(job["message_id"]),
                    "agent_id": agent_id,
                    "sender_id": str(job["sender_id"]),
                    "effective_members": sorted(effective_members_for_chat(conn, crow)),
                    "from_owner": str(job["sender_id"]) == OWNER_AGENT_ID,
                    "workspace_access": eff_ws,
                    "auth_epoch": auth_epoch,
                    "session_epoch": sess_epoch,
                    "run_timeout_sec": run_timeout,
                    "attempt": new_attempt,
                    "message": {
                        "message_id": str(msg["message_id"]),
                        "seq": int(msg["seq"]),
                        "kind": str(msg["kind"]),
                        "subject": str(msg["subject"] or ""),
                        "body": str(msg["body"]),
                    }
                    if msg
                    else None,
                }
                break
        self.events.publish_many(published)
        return claimed_payload

    def heartbeat_job(
        self,
        job_id: str,
        worker_id: str,
        lease_token: str,
        *,
        state: str | None = None,
        progress_note: str | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        published: list[dict[str, Any]] = []
        with self.store.write_tx() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not row:
                raise ApiError(404, "job_not_found", f"Job not found: {job_id}")
            if row["worker_id"] != worker_id or not row["lease_token"] or row["lease_token"] != lease_token:
                raise ApiError(409, "stale_lease", "Lease token does not match active worker")
            if int(row["cancel_requested"] or 0) == 1 or row["state"] == "cancelled":
                return {
                    "ok": False,
                    "cancel_requested": True,
                    "cancel_reason": str(row["cancel_reason"] or "Cancelled"),
                }
            if row["state"] not in ACTIVE_JOB_STATES:
                raise ApiError(409, "invalid_transition", f"Cannot heartbeat job in state '{row['state']}'")
            if float(row["lease_expires_at"] or 0) <= ts:
                raise ApiError(409, "lease_expired", "Job lease has already expired")

            new_state = str(row["state"])
            started_at = row["started_at"]
            if state == "running" and new_state == "claimed":
                new_state = "running"
                started_at = ts
            elif state == "claimed" and new_state == "claimed":
                pass
            elif state is not None and state != new_state:
                raise ApiError(409, "invalid_transition", f"Invalid heartbeat state transition {new_state} -> {state}")

            new_exp = ts + self.config.lease_ttl_sec
            note = str(progress_note)[:240] if progress_note is not None else str(row["progress_note"] or "")
            conn.execute(
                """UPDATE jobs
                   SET state = ?, started_at = ?, lease_expires_at = ?, progress_note = ?, updated_at = ?
                   WHERE job_id = ?""",
                (new_state, started_at, new_exp, note, ts, job_id),
            )
            conn.execute(
                "UPDATE workers SET last_heartbeat_at = ?, state = 'busy', updated_at = ? WHERE worker_id = ?",
                (ts, ts, worker_id),
            )
            published.append(
                record_event(
                    conn,
                    "job.updated",
                    visibility="chat",
                    project_id=row["project_id"],
                    chat_id=str(row["chat_id"]),
                    actor_id=worker_id,
                    payload={"job_id": job_id, "state": new_state, "progress_note": note},
                    created_at=ts,
                )
            )
        self.events.publish_many(published)
        return {
            "ok": True,
            "job_id": job_id,
            "state": new_state,
            "lease_expires_at": new_exp,
            "cancel_requested": False,
        }

    def complete_job(
        self,
        job_id: str,
        worker_id: str,
        lease_token: str,
        result_message_id: str,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        published: list[dict[str, Any]] = []
        with self.store.write_tx() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not row:
                raise ApiError(404, "job_not_found", f"Job not found: {job_id}")
            if row["worker_id"] != worker_id or not row["lease_token"] or row["lease_token"] != lease_token:
                raise ApiError(409, "stale_lease", "Lease token does not match active worker")
            if int(row["cancel_requested"] or 0) == 1 or row["state"] == "cancelled":
                raise ApiError(409, "job_revoked", "Job was cancelled or revoked")
            if row["state"] not in ACTIVE_JOB_STATES:
                raise ApiError(409, "invalid_transition", f"Cannot complete job in state '{row['state']}'")
            if float(row["lease_expires_at"] or 0) <= ts:
                raise ApiError(409, "lease_expired", "Job lease has already expired")

            crow = conn.execute("SELECT * FROM chats WHERE chat_id = ? AND deleted = 0", (row["chat_id"],)).fetchone()
            if not crow or str(row["agent_id"]) not in effective_members_for_chat(conn, crow):
                raise ApiError(409, "job_revoked", "Agent is no longer authorized in this chat")

            orig_msg = conn.execute(
                "SELECT seq FROM messages WHERE message_id = ?", (row["message_id"],)
            ).fetchone()
            res_msg = conn.execute(
                "SELECT message_id, chat_id, sender_id, seq FROM messages WHERE message_id = ?",
                (result_message_id,),
            ).fetchone()
            if (
                not res_msg
                or str(res_msg["chat_id"]) != str(row["chat_id"])
                or str(res_msg["sender_id"]) != str(row["agent_id"])
                or (orig_msg and int(res_msg["seq"]) <= int(orig_msg["seq"]))
            ):
                raise ApiError(400, "invalid_result_message", "result_message_id must be a newer reply from this agent in the same chat")

            conn.execute(
                """UPDATE jobs
                   SET state = 'succeeded', result_message_id = ?, finished_at = ?,
                       lease_expires_at = NULL, updated_at = ?
                   WHERE job_id = ?""",
                (result_message_id, ts, ts, job_id),
            )
            self._release_worker(conn, worker_id, job_id, ts, new_state="idle")
            published.append(
                record_event(
                    conn,
                    "job.updated",
                    visibility="chat",
                    project_id=row["project_id"],
                    chat_id=str(row["chat_id"]),
                    actor_id=worker_id,
                    payload={"job_id": job_id, "state": "succeeded", "result_message_id": result_message_id},
                    created_at=ts,
                )
            )
            updated = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            out = self._job_to_dict(updated)
        self.events.publish_many(published)
        return out

    def fail_job(
        self,
        job_id: str,
        worker_id: str,
        lease_token: str,
        *,
        error_class: str,
        error_code: str = "",
        error_message: str = "",
        pre_execution: bool = False,
        retry_after: float | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        if error_class not in ERROR_CLASSES:
            raise ApiError(400, "invalid_error_class", f"Invalid error_class: {error_class}")
        ts = time.time() if now is None else float(now)
        clean_err = " ".join(str(error_message or error_class).split())[:300]
        clean_code = str(error_code or error_class)[:60]
        published: list[dict[str, Any]] = []
        with self.store.write_tx() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not row:
                raise ApiError(404, "job_not_found", f"Job not found: {job_id}")
            if row["worker_id"] != worker_id or not row["lease_token"] or row["lease_token"] != lease_token:
                raise ApiError(409, "stale_lease", "Lease token does not match active worker")
            if row["state"] not in ACTIVE_JOB_STATES:
                raise ApiError(409, "invalid_transition", f"Cannot fail job in state '{row['state']}'")

            agent_id = str(row["agent_id"])
            cid = str(row["chat_id"])
            pid = row["project_id"]
            attempt = int(row["attempt"] or 1)
            max_attempts = int(row["max_attempts"] or 3)
            sys_posted = int(row["system_event_posted"] or 0)
            new_worker_state = "idle"
            next_retry_after: float | None = None
            post_notice: tuple[str, str] | None = None

            if error_class == "transient" and (pre_execution or row["state"] == "claimed") and attempt < max_attempts:
                new_state = "deferred"
                next_retry_after = retry_after if retry_after is not None else (ts + min(60.0, 5.0 * (2 ** (attempt - 1))))
                finished_at = None
            elif error_class == "rate_limited":
                new_state = "deferred"
                next_retry_after = retry_after if retry_after is not None else (ts + 300.0)
                finished_at = None
                if not sys_posted:
                    wait_min = max(1, int(round((next_retry_after - ts) / 60.0)))
                    post_notice = (
                        "job_deferred_rate_limited",
                        f"Job for `{agent_id}` was deferred due to rate limit/quota; retrying in ~{wait_min}m.",
                    )
            elif error_class == "auth_required":
                new_state = "failed"
                finished_at = ts
                new_worker_state = "auth_required"
                conn.execute(
                    "UPDATE workers SET auth_required = 1, auth_error = ?, state = 'auth_required', active_job_id = NULL, updated_at = ? WHERE worker_id = ?",
                    (clean_err, ts, worker_id),
                )
                if not sys_posted:
                    post_notice = (
                        "job_failed_auth_required",
                        f"Job for `{agent_id}` failed: authentication required ({clean_err}).",
                    )
            elif error_class in ("workspace_unavailable", "revoked"):
                new_state = "failed"
                finished_at = ts
                if not sys_posted:
                    post_notice = (
                        f"job_failed_{error_class}",
                        f"Job for `{agent_id}` failed ({error_class}): {clean_err}",
                    )
            elif error_class == "skipped":
                new_state = "skipped"
                finished_at = ts
            elif error_class == "timeout":
                # Never blindly auto-retry timeouts (especially mid-run read_write edits).
                new_state = "timed_out"
                finished_at = ts
                if not sys_posted:
                    post_notice = (
                        "job_timed_out",
                        f"Job for `{agent_id}` timed out ({row['effective_workspace_access'] or 'chat_only'}): {clean_err}. Use Retry if safe.",
                    )
            else:
                new_state = "failed"
                finished_at = ts
                if not sys_posted:
                    post_notice = (
                        "job_failed",
                        f"Job for `{agent_id}` failed ({clean_code}): {clean_err}",
                    )

            conn.execute(
                """UPDATE jobs
                   SET state = ?, lease_expires_at = NULL, finished_at = ?, retry_after = ?,
                       error_class = ?, error_code = ?, error_message = ?,
                       system_event_posted = CASE WHEN ? THEN 1 ELSE system_event_posted END,
                       updated_at = ?
                   WHERE job_id = ?""",
                (
                    new_state,
                    finished_at,
                    next_retry_after,
                    error_class,
                    clean_code,
                    clean_err,
                    1 if post_notice else 0,
                    ts,
                    job_id,
                ),
            )
            if error_class != "auth_required":
                self._release_worker(conn, worker_id, job_id, ts, new_state=new_worker_state)

            published.append(
                record_event(
                    conn,
                    "job.updated",
                    visibility="chat",
                    project_id=pid,
                    chat_id=cid,
                    actor_id=worker_id,
                    payload={"job_id": job_id, "state": new_state, "error_class": error_class, "error_code": clean_code},
                    created_at=ts,
                )
            )
            if post_notice:
                _, sys_ev = post_system_event(
                    conn,
                    cid,
                    post_notice[0],
                    post_notice[1],
                    job_id=job_id,
                    now=ts,
                )
                published.append(sys_ev)
            updated = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            out = self._job_to_dict(updated)
        self.events.publish_many(published)
        return out

    def cancel_job(
        self,
        principal: AuthPrincipal,
        job_id: str,
        *,
        reason: str = "",
        now: float | None = None,
    ) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        clean_reason = " ".join(str(reason or "Cancelled by user").split())[:200]
        published: list[dict[str, Any]] = []
        with self.store.write_tx() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not principal.is_owner:
                if not row or str(row["agent_id"]) != (principal.agent_id or ""):
                    raise ApiError(403, "forbidden", "Not authorized to cancel this job")
            if not row:
                raise ApiError(404, "job_not_found", f"Job not found: {job_id}")
            if row["state"] not in OPEN_JOB_STATES:
                raise ApiError(409, "not_cancellable", f"Job in state '{row['state']}' cannot be cancelled")
            conn.execute(
                """UPDATE jobs
                   SET state = 'cancelled', cancel_requested = 1, cancel_reason = ?,
                       cancel_notified = 0, error_class = 'cancelled', error_code = 'cancelled',
                       error_message = ?, finished_at = ?, lease_expires_at = NULL, updated_at = ?
                   WHERE job_id = ?""",
                (clean_reason, clean_reason, ts, ts, job_id),
            )
            self._release_worker(conn, row["worker_id"], job_id, ts, new_state="idle")
            published.append(
                record_event(
                    conn,
                    "job.cancelled",
                    visibility="chat",
                    project_id=row["project_id"],
                    chat_id=str(row["chat_id"]),
                    actor_id=principal.agent_id or principal.principal_id,
                    payload={"job_id": job_id, "agent_id": row["agent_id"], "worker_id": row["worker_id"], "reason": clean_reason},
                    created_at=ts,
                )
            )
            updated = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            out = self._job_to_dict(updated)
        self.events.publish_many(published)
        return out

    def retry_job(
        self,
        principal: AuthPrincipal,
        job_id: str,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        if not principal.is_owner:
            raise ApiError(403, "forbidden", "Only owners may manually retry jobs")
        ts = time.time() if now is None else float(now)
        published: list[dict[str, Any]] = []
        with self.store.write_tx() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not row:
                raise ApiError(404, "job_not_found", f"Job not found: {job_id}")
            if row["state"] not in RETRYABLE_STATES:
                raise ApiError(409, "not_retryable", f"Job in state '{row['state']}' cannot be retried")
            cid = str(row["chat_id"])
            pid = row["project_id"]
            aid = str(row["agent_id"])
            ws_cap = enqueue_workspace_cap(conn, pid, aid)
            run_timeout = (
                int(self.config.read_write_timeout_sec)
                if ws_cap == "read_write"
                else int(self.config.chat_read_timeout_sec)
            )
            auth_epoch = int(row["auth_epoch"] or 1)
            if pid:
                erow = conn.execute("SELECT auth_epoch FROM projects WHERE project_id = ?", (pid,)).fetchone()
                if erow:
                    auth_epoch = int(erow["auth_epoch"] or 1)
            srow = conn.execute(
                "SELECT session_epoch FROM chat_members WHERE chat_id = ? AND agent_id = ?",
                (cid, aid),
            ).fetchone()
            sess_epoch = int(srow["session_epoch"] or 0) if srow else int(row["session_epoch"] or 0)
            new_job_id = new_ulid(int(ts * 1000))
            conn.execute(
                """INSERT INTO jobs
                   (job_id, chat_id, project_id, message_id, agent_id, sender_id,
                    state, queue_expires_at, run_timeout_sec, hops,
                    workspace_access_cap, auth_epoch, session_epoch, retry_of_job_id,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    new_job_id,
                    cid,
                    pid,
                    row["message_id"],
                    aid,
                    row["sender_id"],
                    ts + self.config.queue_ttl_sec,
                    run_timeout,
                    int(row["hops"] or 0),
                    ws_cap,
                    auth_epoch,
                    sess_epoch,
                    job_id,
                    ts,
                    ts,
                ),
            )
            published.append(
                record_event(
                    conn,
                    "job.queued",
                    visibility="chat",
                    project_id=pid,
                    chat_id=cid,
                    actor_id=OWNER_AGENT_ID,
                    payload={"job_id": new_job_id, "retry_of_job_id": job_id, "agent_id": aid},
                    created_at=ts,
                )
            )
            created = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (new_job_id,)).fetchone()
            out = self._job_to_dict(created)
        self.events.publish_many(published)
        return out

    def sweep_jobs(self, *, now: float | None = None) -> dict[str, int]:
        ts = time.time() if now is None else float(now)
        counts = {"promoted": 0, "queue_expired": 0, "re_deferred": 0, "timed_out": 0}
        published: list[dict[str, Any]] = []
        with self.store.write_tx() as conn:
            # 1. Promote due deferred jobs back to queued
            due_rows = conn.execute(
                """SELECT job_id, chat_id, project_id, agent_id FROM jobs
                   WHERE state = 'deferred' AND cancel_requested = 0
                     AND queue_expires_at > ? AND (retry_after IS NULL OR retry_after <= ?)""",
                (ts, ts),
            ).fetchall()
            for r in due_rows:
                conn.execute(
                    "UPDATE jobs SET state = 'queued', retry_after = NULL, updated_at = ? WHERE job_id = ?",
                    (ts, r["job_id"]),
                )
                counts["promoted"] += 1
                published.append(
                    record_event(
                        conn,
                        "job.updated",
                        visibility="chat",
                        project_id=r["project_id"],
                        chat_id=str(r["chat_id"]),
                        actor_id="system",
                        payload={"job_id": r["job_id"], "state": "queued"},
                        created_at=ts,
                    )
                )

            # 2. Expire queued/deferred jobs past queue_ttl_sec
            exp_rows = conn.execute(
                """SELECT job_id, chat_id, project_id, agent_id, system_event_posted
                   FROM jobs
                   WHERE state IN ('queued', 'deferred') AND cancel_requested = 0 AND queue_expires_at <= ?""",
                (ts,),
            ).fetchall()
            for r in exp_rows:
                conn.execute(
                    """UPDATE jobs
                       SET state = 'timed_out', error_class = 'timeout', error_code = 'queue_ttl_expired',
                           error_message = 'Job expired in queue before a worker claimed it',
                           finished_at = ?, system_event_posted = 1, updated_at = ?
                       WHERE job_id = ?""",
                    (ts, ts, r["job_id"]),
                )
                counts["queue_expired"] += 1
                published.append(
                    record_event(
                        conn,
                        "job.updated",
                        visibility="chat",
                        project_id=r["project_id"],
                        chat_id=str(r["chat_id"]),
                        actor_id="system",
                        payload={"job_id": r["job_id"], "state": "timed_out", "error_code": "queue_ttl_expired"},
                        created_at=ts,
                    )
                )
                if not int(r["system_event_posted"] or 0):
                    _, sys_ev = post_system_event(
                        conn,
                        str(r["chat_id"]),
                        "queue_ttl_expired",
                        f"Queued job for `{r['agent_id']}` expired before a worker became available. Use Retry to re-enqueue.",
                        job_id=str(r["job_id"]),
                        now=ts,
                    )
                    published.append(sys_ev)

            # 3. Reap expired claimed/running leases or exceeded run_timeout_sec
            stale_rows = conn.execute(
                """SELECT job_id, chat_id, project_id, agent_id, worker_id, state,
                          attempt, max_attempts, effective_workspace_access, system_event_posted,
                          started_at, run_timeout_sec, lease_expires_at
                   FROM jobs
                   WHERE state IN ('claimed', 'running') AND cancel_requested = 0
                     AND (
                       (lease_expires_at IS NOT NULL AND lease_expires_at <= ?)
                       OR (started_at IS NOT NULL AND started_at + run_timeout_sec <= ?)
                     )""",
                (ts, ts),
            ).fetchall()
            for r in stale_rows:
                jid = str(r["job_id"])
                self._release_worker(conn, r["worker_id"], jid, ts, new_state="idle")
                run_cap_hit = r["started_at"] is not None and (float(r["started_at"]) + int(r["run_timeout_sec"])) <= ts
                if r["state"] == "claimed" and not run_cap_hit and int(r["attempt"] or 0) < int(r["max_attempts"] or 3):
                    conn.execute(
                        """UPDATE jobs
                           SET state = 'deferred', retry_after = ?, lease_expires_at = NULL,
                               error_class = 'transient', error_code = 'claim_lease_expired',
                               error_message = 'Worker lease expired before execution started',
                               updated_at = ?
                           WHERE job_id = ?""",
                        (ts + 5.0, ts, jid),
                    )
                    counts["re_deferred"] += 1
                    published.append(
                        record_event(
                            conn,
                            "job.updated",
                            visibility="chat",
                            project_id=r["project_id"],
                            chat_id=str(r["chat_id"]),
                            actor_id="system",
                            payload={"job_id": jid, "state": "deferred", "error_code": "claim_lease_expired"},
                            created_at=ts,
                        )
                    )
                else:
                    code = "run_timeout_exceeded" if run_cap_hit else "lease_expired"
                    msg = (
                        f"Job for `{r['agent_id']}` exceeded execution cap ({r['run_timeout_sec']}s, {r['effective_workspace_access'] or 'chat_only'}). Not auto-retried."
                        if run_cap_hit
                        else f"Job for `{r['agent_id']}` lost worker heartbeat and timed out ({r['effective_workspace_access'] or 'chat_only'}). Not auto-retried."
                    )
                    conn.execute(
                        """UPDATE jobs
                           SET state = 'timed_out', lease_expires_at = NULL, finished_at = ?,
                               error_class = 'timeout', error_code = ?, error_message = ?,
                               system_event_posted = 1, updated_at = ?
                           WHERE job_id = ?""",
                        (ts, code, msg[:300], ts, jid),
                    )
                    counts["timed_out"] += 1
                    published.append(
                        record_event(
                            conn,
                            "job.updated",
                            visibility="chat",
                            project_id=r["project_id"],
                            chat_id=str(r["chat_id"]),
                            actor_id="system",
                            payload={"job_id": jid, "state": "timed_out", "error_code": code},
                            created_at=ts,
                        )
                    )
                    if not int(r["system_event_posted"] or 0):
                        _, sys_ev = post_system_event(
                            conn,
                            str(r["chat_id"]),
                            code,
                            msg,
                            job_id=jid,
                            now=ts,
                        )
                        published.append(sys_ev)

        self.events.publish_many(published)
        return counts
