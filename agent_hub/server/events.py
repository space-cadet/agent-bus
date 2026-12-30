"""Audit event persistence and thread-safe async SSE pub/sub."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from typing import Any


class EventHub:
    """Thread-safe fan-out bus bridging sync DB transactions to async SSE streams."""

    def __init__(self, max_queue_size: int = 256) -> None:
        self._lock = threading.Lock()
        self._max_queue_size = max_queue_size
        self._subscribers: dict[int, tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = {}
        self._next_id = 1

    def subscribe(self) -> tuple[int, asyncio.Queue[dict[str, Any]]]:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._max_queue_size)
        with self._lock:
            sid = self._next_id
            self._next_id += 1
            self._subscribers[sid] = (loop, q)
        return sid, q

    def unsubscribe(self, sid: int) -> None:
        with self._lock:
            self._subscribers.pop(sid, None)

    def publish(self, event: dict[str, Any]) -> None:
        with self._lock:
            subs = list(self._subscribers.values())
        for loop, q in subs:
            try:
                loop.call_soon_threadsafe(self._enqueue_nowait, q, event)
            except RuntimeError:
                pass

    def publish_many(self, events: list[dict[str, Any]]) -> None:
        for ev in events:
            self.publish(ev)

    @staticmethod
    def _enqueue_nowait(q: asyncio.Queue[dict[str, Any]], event: dict[str, Any]) -> None:
        if q.full():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:
            pass


def record_event(
    conn: sqlite3.Connection,
    event_type: str,
    *,
    visibility: str = "chat",
    project_id: str | None = None,
    chat_id: str | None = None,
    actor_id: str = "",
    payload: dict[str, Any] | None = None,
    created_at: float | None = None,
) -> dict[str, Any]:
    """Insert an audit_events row inside the caller's active transaction."""
    ts = time.time() if created_at is None else float(created_at)
    clean_payload = payload or {}
    cur = conn.execute(
        """INSERT INTO audit_events
           (event_type, project_id, chat_id, actor_id, visibility, payload_json, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            event_type,
            project_id,
            chat_id,
            actor_id,
            visibility,
            json.dumps(clean_payload, ensure_ascii=False),
            ts,
        ),
    )
    return {
        "event_id": int(cur.lastrowid),
        "event_type": event_type,
        "project_id": project_id,
        "chat_id": chat_id,
        "actor_id": actor_id,
        "visibility": visibility,
        "payload": clean_payload,
        "created_at": ts,
    }


def list_events_after(
    conn: sqlite3.Connection,
    last_event_id: int,
    *,
    limit: int = 200,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT event_id, event_type, project_id, chat_id, actor_id, visibility, payload_json, created_at
           FROM audit_events
           WHERE event_id > ?
           ORDER BY event_id ASC
           LIMIT ?""",
        (int(last_event_id), max(1, min(1000, int(limit)))),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        out.append(
            {
                "event_id": int(r["event_id"]),
                "event_type": r["event_type"],
                "project_id": r["project_id"],
                "chat_id": r["chat_id"],
                "actor_id": r["actor_id"],
                "visibility": r["visibility"],
                "payload": json.loads(r["payload_json"] or "{}"),
                "created_at": float(r["created_at"]),
            }
        )
    return out
