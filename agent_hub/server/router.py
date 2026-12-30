"""Message routing, auth-first validation, strict canonical addressing, and system events."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from typing import Any

from agent_hub.server.auth import AuthPrincipal
from agent_hub.server.chats import ChatService
from agent_hub.server.config import ServerConfig
from agent_hub.server.directory import DirectoryService
from agent_hub.server.errors import ApiError
from agent_hub.server.events import EventHub, record_event
from agent_hub.server.projects import effective_members_for_chat, enqueue_workspace_cap
from agent_hub.server.store import OWNER_AGENT_ID, OWNER_PRINCIPAL_ID, SYSTEM_AGENT_ID, HubStore
from agent_hub.ulid import new_ulid

VALID_MESSAGE_KINDS = {
    "chat",
    "handoff",
    "question",
    "result",
    "system_event",
    "proposal",
    "critique",
    "instruction",
    "note",
}
MENTION_RE = re.compile(r"(?:^|(?<=\s))@([a-z][a-z0-9._-]{1,31})\b", re.IGNORECASE)


def extract_mentions(text: str) -> list[str]:
    seen: list[str] = []
    for match in MENTION_RE.finditer(text or ""):
        token = match.group(1).lower().rstrip(".,:;!?")
        if token and token not in seen:
            seen.append(token)
    return seen


def normalize_recipients(raw_to: Any) -> list[str]:
    if raw_to is None:
        return ["all"]
    if isinstance(raw_to, str):
        items = [part.strip().lower() for part in raw_to.split(",") if part.strip()]
    elif isinstance(raw_to, list):
        items = [str(part).strip().lower() for part in raw_to if str(part).strip()]
    else:
        raise ApiError(400, "invalid_recipients", "to must be a list of canonical IDs or comma-separated string")
    if not items:
        return ["all"]
    deduped: list[str] = []
    for item in items:
        if item not in deduped:
            deduped.append(item)
    return deduped


def post_system_event(
    conn: sqlite3.Connection,
    chat_id: str,
    code: str,
    body: str,
    *,
    job_id: str | None = None,
    subject: str = "",
    extra_meta: dict[str, Any] | None = None,
    now: float | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Insert a system_event message inside an active write transaction."""
    ts = time.time() if now is None else float(now)
    crow = conn.execute(
        "SELECT project_id, last_seq FROM chats WHERE chat_id = ?", (chat_id,)
    ).fetchone()
    if not crow:
        raise LookupError(f"Chat not found: {chat_id}")
    next_seq = int(crow["last_seq"] or 0) + 1
    mid = new_ulid(int(ts * 1000))
    meta: dict[str, Any] = {"event_code": code}
    if job_id:
        meta["job_id"] = job_id
    if extra_meta:
        meta.update(extra_meta)
    conn.execute(
        """INSERT INTO messages
           (message_id, chat_id, seq, sender_id, kind, subject, reply_to_message_id,
            recipients_json, mentions_json, body, refs_json, meta_json, created_at)
           VALUES (?, ?, ?, ?, 'system_event', ?, NULL, '["all"]', '[]', ?, '[]', ?, ?)""",
        (mid, chat_id, next_seq, SYSTEM_AGENT_ID, subject[:160], body.strip(), json.dumps(meta), ts),
    )
    conn.execute(
        "UPDATE chats SET last_seq = ?, last_message_at = ?, updated_at = ? WHERE chat_id = ?",
        (next_seq, ts, ts, chat_id),
    )
    msg_row = conn.execute("SELECT * FROM messages WHERE message_id = ?", (mid,)).fetchone()
    msg_dict = ChatService.message_to_dict(msg_row)
    ev = record_event(
        conn,
        "message.posted",
        visibility="chat",
        project_id=crow["project_id"],
        chat_id=chat_id,
        actor_id=SYSTEM_AGENT_ID,
        payload={
            "message_id": mid,
            "chat_id": chat_id,
            "seq": next_seq,
            "sender_id": SYSTEM_AGENT_ID,
            "kind": "system_event",
            "event_code": code,
        },
        created_at=ts,
    )
    return msg_dict, ev


class RouterService:
    def __init__(
        self,
        store: HubStore,
        config: ServerConfig,
        directory: DirectoryService,
        events: EventHub,
    ) -> None:
        self.store = store
        self.config = config
        self.directory = directory
        self.events = events

    def _run_timeout_for(self, workspace_access_cap: str) -> int:
        if workspace_access_cap == "read_write":
            return int(self.config.read_write_timeout_sec)
        return int(self.config.chat_read_timeout_sec)

    def _agent_online(self, conn: sqlite3.Connection, agent_id: str, now: float) -> bool:
        cutoff = now - self.config.worker_online_ttl_sec
        row = conn.execute(
            """SELECT 1 FROM workers
               WHERE agent_id = ? AND last_heartbeat_at >= ? AND state != 'offline'
               LIMIT 1""",
            (agent_id, cutoff),
        ).fetchone()
        return row is not None

    def post_message(
        self,
        principal: AuthPrincipal,
        chat_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        body = str(payload.get("body") or "").strip()
        if not body:
            raise ApiError(400, "empty_body", "Message body cannot be empty")
        kind = str(payload.get("kind") or "chat").strip().lower()
        if kind not in VALID_MESSAGE_KINDS:
            raise ApiError(400, "invalid_kind", f"Invalid message kind: {kind}")
        if kind == "system_event" and not principal.is_owner:
            raise ApiError(403, "forbidden", "Only owners or the server may post system_event messages")

        subject = " ".join(str(payload.get("subject") or "").split())[:160]
        reply_to = str(payload.get("reply_to_message_id") or "").strip() or None
        refs = [str(r)[:240] for r in (payload.get("refs") or []) if str(r).strip()][:50]
        sender_id = OWNER_AGENT_ID if principal.is_owner else (principal.agent_id or "")
        if not sender_id:
            raise ApiError(403, "forbidden", "Principal has no bound agent identity")
        raw_targets = normalize_recipients(payload.get("to"))
        now = time.time()
        published: list[dict[str, Any]] = []

        with self.store.write_tx() as conn:
            # 1. Fetch chat; enforce 403 zero-metadata BEFORE any recipient validation!
            chat_row = conn.execute(
                "SELECT * FROM chats WHERE chat_id = ? AND deleted = 0", (chat_id,)
            ).fetchone()
            if not principal.is_owner:
                if not chat_row or not ChatService.can_access_chat(conn, principal, chat_row):
                    raise ApiError(403, "forbidden", "Not authorized to post in this chat")
            if not chat_row:
                raise ApiError(404, "chat_not_found", f"Chat not found: {chat_id}")

            # 2. Validate sender exists and recipients are strictly canonical room members / humans / "all"
            room_members = effective_members_for_chat(conn, chat_row)
            humans = self.directory.human_agent_ids(conn)
            allowed_canonical = room_members | humans
            invalid_targets = [
                t for t in raw_targets if t != "all" and t not in allowed_canonical
            ]
            if invalid_targets:
                details = self.directory.build_invalid_recipients_error(
                    conn, invalid_targets, room_members
                )
                raise ApiError(
                    400,
                    "invalid_recipients",
                    f"Invalid or unauthorized recipient(s): {', '.join(invalid_targets)}",
                    details,
                )

            if reply_to:
                rrow = conn.execute(
                    "SELECT message_id FROM messages WHERE message_id = ? AND chat_id = ?",
                    (reply_to, chat_id),
                ).fetchone()
                if not rrow:
                    raise ApiError(400, "invalid_reply_to", f"reply_to_message_id not found in this chat: {reply_to}")

            # 3. Atomic message insert
            next_seq = int(chat_row["last_seq"] or 0) + 1
            message_id = new_ulid(int(now * 1000))
            mentions = extract_mentions(body)
            conn.execute(
                """INSERT INTO messages
                   (message_id, chat_id, seq, sender_id, kind, subject, reply_to_message_id,
                    recipients_json, mentions_json, body, refs_json, meta_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', ?)""",
                (
                    message_id,
                    chat_id,
                    next_seq,
                    sender_id,
                    kind,
                    subject,
                    reply_to,
                    json.dumps(raw_targets),
                    json.dumps(mentions),
                    body,
                    json.dumps(refs),
                    now,
                ),
            )
            conn.execute(
                "UPDATE chats SET last_seq = ?, last_message_at = ?, updated_at = ? WHERE chat_id = ?",
                (next_seq, now, now, chat_id),
            )
            # Advance sender's own read cursor to this message seq
            cursor_pid = OWNER_PRINCIPAL_ID if principal.is_owner else principal.principal_id
            conn.execute(
                """INSERT INTO read_cursors(principal_id, chat_id, last_read_seq, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(principal_id, chat_id) DO UPDATE SET
                     last_read_seq = MAX(read_cursors.last_read_seq, excluded.last_read_seq),
                     updated_at = excluded.updated_at""",
                (cursor_pid, chat_id, next_seq, now),
            )
            project_id = chat_row["project_id"]
            msg_row = conn.execute("SELECT * FROM messages WHERE message_id = ?", (message_id,)).fetchone()
            msg_dict = ChatService.message_to_dict(msg_row)
            published.append(
                record_event(
                    conn,
                    "message.posted",
                    visibility="chat",
                    project_id=project_id,
                    chat_id=chat_id,
                    actor_id=sender_id,
                    payload={
                        "message_id": message_id,
                        "chat_id": chat_id,
                        "seq": next_seq,
                        "sender_id": sender_id,
                        "kind": kind,
                        "recipients": raw_targets,
                    },
                    created_at=now,
                )
            )

            # 4. Determine routed agent jobs inside the same transaction
            enqueued: list[dict[str, Any]] = []
            offline: list[str] = []
            skipped: list[dict[str, str]] = []
            is_human_sender = sender_id in humans
            should_route = (
                kind != "system_event"
                and str(chat_row["autonomy"]) == "auto"
                and not (reply_to is not None and kind == "result" and not is_human_sender)
            )
            if should_route:
                explicit_agents = {t for t in raw_targets if t != "all" and t in room_members}
                mentioned_agents = {m for m in mentions if m in room_members}
                target_agents = set(explicit_agents) | set(mentioned_agents)
                if "all" in raw_targets and not mentioned_agents and is_human_sender and int(chat_row["human_broadcast"] or 0) == 1:
                    target_agents |= set(room_members)
                target_agents -= ({sender_id} | humans)

                prev_hop_row = conn.execute(
                    "SELECT hops FROM jobs WHERE chat_id = ? ORDER BY created_at DESC LIMIT 1",
                    (chat_id,),
                ).fetchone()
                hops = 0 if is_human_sender else (int(prev_hop_row["hops"]) if prev_hop_row else 0) + 1
                max_hops = int(chat_row["max_a2a_hops"])
                if target_agents and hops > max_hops:
                    for agent_id in sorted(target_agents):
                        skipped.append({"agent_id": agent_id, "reason": "hop_limit"})
                    _, sys_ev = post_system_event(
                        conn,
                        chat_id,
                        "hop_limit_reached",
                        f"Automatic agent handoff paused after reaching hop limit ({max_hops}). Send a new message to continue.",
                        now=now,
                    )
                    published.append(sys_ev)
                else:
                    auth_epoch = 1
                    if project_id:
                        erow = conn.execute(
                            "SELECT auth_epoch FROM projects WHERE project_id = ?",
                            (project_id,),
                        ).fetchone()
                        if erow:
                            auth_epoch = int(erow["auth_epoch"] or 1)
                    for agent_id in sorted(target_agents):
                        ws_cap = enqueue_workspace_cap(conn, project_id, agent_id)
                        run_timeout = self._run_timeout_for(ws_cap)
                        srow = conn.execute(
                            "SELECT session_epoch FROM chat_members WHERE chat_id = ? AND agent_id = ?",
                            (chat_id, agent_id),
                        ).fetchone()
                        sess_epoch = int(srow["session_epoch"] or 0) if srow else 0
                        job_id = new_ulid(int(now * 1000))
                        conn.execute(
                            """INSERT INTO jobs
                               (job_id, chat_id, project_id, message_id, agent_id, sender_id,
                                state, queue_expires_at, run_timeout_sec, hops,
                                workspace_access_cap, auth_epoch, session_epoch,
                                created_at, updated_at)
                               VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                job_id,
                                chat_id,
                                project_id,
                                message_id,
                                agent_id,
                                sender_id,
                                now + self.config.queue_ttl_sec,
                                run_timeout,
                                hops,
                                ws_cap,
                                auth_epoch,
                                sess_epoch,
                                now,
                                now,
                            ),
                        )
                        is_up = self._agent_online(conn, agent_id, now)
                        if not is_up:
                            offline.append(agent_id)
                        enqueued.append(
                            {
                                "job_id": job_id,
                                "agent_id": agent_id,
                                "state": "queued",
                                "online": is_up,
                                "workspace_access_cap": ws_cap,
                                "run_timeout_sec": run_timeout,
                            }
                        )
                        published.append(
                            record_event(
                                conn,
                                "job.queued",
                                visibility="chat",
                                project_id=project_id,
                                chat_id=chat_id,
                                actor_id=sender_id,
                                payload={
                                    "job_id": job_id,
                                    "chat_id": chat_id,
                                    "project_id": project_id,
                                    "agent_id": agent_id,
                                    "message_id": message_id,
                                },
                                created_at=now,
                            )
                        )

        self.events.publish_many(published)
        return {
            "message": msg_dict,
            "delivery": {
                "enqueued": enqueued,
                "offline": offline,
                "skipped": skipped,
            },
        }
