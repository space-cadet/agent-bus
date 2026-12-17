#!/usr/bin/env python3
"""Zero-dependency stdio MCP server + CLI for multi-agent communication in this repo.

Designed for heterogeneous agents (Neon/Antigravity, Claude Desktop, Dot via
connected Mac) sharing a single Mac-local SQLite database in WAL mode — kept
OUTSIDE OwnCloud so cloud sync never touches live SQLite WAL/SHM files.

Modes:
  MCP stdio (default):  python3 scripts/agent_bus_mcp.py
  CLI (for Dot / shell): python3 scripts/agent_bus_mcp.py --cli <subcommand> ...

Environment variables:
  AGENT_NAME        Caller identity: neon (or antigravity) | claude | dot
  AGENT_ALIASES     Optional comma-separated aliases (e.g. "antigravity" for neon)
  AGENT_BUS_DIR     Mac-local dir for bus.sqlite & board.md
                    (default: ~/.agent-bus/thermal-intertwiners)
  AGENT_BUS_NOTIFY  "1" to enable macOS notifications on post_message (default: "0")
"""

from __future__ import annotations

import argparse
import datetime
import hmac
import http.server
import json
import os
import platform
import secrets
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
BASE_BUS_DIR = Path(os.environ.get("AGENT_BUS_BASE_DIR", str(Path.home() / ".agent-bus"))).expanduser().resolve()
PROJECT_SLUG = os.environ.get("AGENT_BUS_PROJECT", "").strip() or "default"
REPO_ROOT = Path(os.environ.get("AGENT_BUS_REPO_ROOT", str(Path.cwd()))).expanduser().resolve()
DEFAULT_BUS_DIR = BASE_BUS_DIR / PROJECT_SLUG
BUS_DIR = Path(os.environ.get("AGENT_BUS_DIR", str(DEFAULT_BUS_DIR))).expanduser().resolve()
DB_PATH = BUS_DIR / "bus.sqlite"
BOARD_PATH = BUS_DIR / "board.md"
AGENT_NAME = os.environ.get("AGENT_NAME", "").strip().lower() or "unknown"
AGENT_ALIASES = {
    a.strip().lower()
    for a in os.environ.get("AGENT_ALIASES", "").split(",")
    if a.strip()
}
REMOTE_URL = os.environ.get("AGENT_BUS_URL", "").strip().rstrip("/")
REMOTE_TOKEN = os.environ.get("AGENT_BUS_TOKEN", "").strip()
NOTIFY_ENABLED = os.environ.get("AGENT_BUS_NOTIFY", "0").strip().lower() in ("1", "true", "yes", "on")

SUPPORTED_PROTOCOLS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
VALID_KINDS = {"proposal", "result", "critique", "question", "handoff", "instruction", "note"}
VALID_STATES = {"working", "waiting", "blocked", "idle"}


def set_project_dir(project: str | None = None, bus_dir: Path | None = None) -> None:
    global PROJECT_SLUG, BUS_DIR, DB_PATH, BOARD_PATH
    if bus_dir is not None:
        BUS_DIR = bus_dir.expanduser().resolve()
        PROJECT_SLUG = BUS_DIR.name
    elif project:
        PROJECT_SLUG = project.strip()
        BUS_DIR = (BASE_BUS_DIR / PROJECT_SLUG).resolve()
    DB_PATH = BUS_DIR / "bus.sqlite"
    BOARD_PATH = BUS_DIR / "board.md"


def now_ist() -> str:
    return datetime.datetime.now(IST).isoformat(timespec="seconds")


def get_conn() -> sqlite3.Connection:
    BUS_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


def init_db() -> None:
    conn = get_conn()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                thread_id TEXT NOT NULL,
                sender TEXT NOT NULL,
                recipient TEXT NOT NULL,
                kind TEXT NOT NULL,
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                refs_json TEXT NOT NULL DEFAULT '[]'
            );
            CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id, id);

            CREATE TABLE IF NOT EXISTS cursors (
                agent TEXT PRIMARY KEY,
                last_read_id INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS locks (
                resource TEXT PRIMARY KEY,
                owner TEXT NOT NULL,
                reason TEXT NOT NULL,
                acquired_at TEXT NOT NULL,
                expires_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS presence (
                agent TEXT PRIMARY KEY,
                state TEXT NOT NULL,
                task TEXT NOT NULL DEFAULT '',
                note TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                event_type TEXT NOT NULL,
                agent TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '',
                payload_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_events_id ON events(id DESC);
            """
        )
    finally:
        conn.close()


def log_event(
    conn: sqlite3.Connection,
    event_type: str,
    agent: str,
    summary: str,
    payload: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        "INSERT INTO events (created_at, event_type, agent, summary, payload_json) VALUES (?, ?, ?, ?, ?)",
        (now_ist(), event_type, agent, summary, json.dumps(payload or {}, ensure_ascii=False)),
    )


def prune_expired_locks(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM locks WHERE expires_at <= ?", (time.time(),))


def caller_names(caller: str, extra_aliases: set[str] | None = None) -> set[str]:
    names = {caller}
    if caller == AGENT_NAME:
        names |= AGENT_ALIASES
    if extra_aliases:
        names |= extra_aliases
    return names


def recipient_matches(recipient: str, names: set[str]) -> bool:
    targets = {t.strip().lower() for t in recipient.split(",") if t.strip()}
    return "all" in targets or bool(targets & names)


def normalize_resource(resource: str) -> str:
    res = resource.strip()
    if not res:
        return res
    try:
        p = Path(res)
        if p.is_absolute():
            rel = p.resolve().relative_to(REPO_ROOT.resolve())
            return rel.as_posix()
    except Exception:
        pass
    return res.lstrip("./")


def maybe_notify(sender: str, recipient: str, thread_id: str, subject: str) -> None:
    if not NOTIFY_ENABLED or platform.system() != "Darwin":
        return
    title = f"Agent Bus · #{thread_id}"
    subtitle = f"{sender} → {recipient}"
    msg = subject[:120].replace("\\", "\\\\").replace('"', '\\"')
    sub = subtitle.replace("\\", "\\\\").replace('"', '\\"')
    tit = title.replace("\\", "\\\\").replace('"', '\\"')
    script = f'display notification "{msg}" with title "{tit}" subtitle "{sub}"'
    try:
        subprocess.run(
            ["osascript", "-e", script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
            check=False,
        )
    except Exception:
        pass


def render_board(conn: sqlite3.Connection) -> None:
    prune_expired_locks(conn)
    pres = conn.execute("SELECT agent, state, task, note, updated_at FROM presence ORDER BY agent").fetchall()
    cursors = {r["agent"]: r["last_read_id"] for r in conn.execute("SELECT agent, last_read_id FROM cursors").fetchall()}
    locks = conn.execute("SELECT resource, owner, reason, acquired_at, expires_at FROM locks ORDER BY resource").fetchall()
    msgs = conn.execute("SELECT * FROM messages ORDER BY id DESC LIMIT 100").fetchall()

    lines: list[str] = [
        f"# Agent Bus Board (`{BUS_DIR.name}`)",
        "",
        f"*Updated: {now_ist()} · Auto-generated mirror of `{DB_PATH}` (do not edit manually)*",
        "",
        "## Agent Presence",
        "",
    ]
    if pres:
        lines.append("| Agent | State | Read ≤ | Task | Note | Updated |")
        lines.append("|---|---|---|---|---|---|")
        for r in pres:
            rid = cursors.get(r["agent"], 0)
            lines.append(f"| `{r['agent']}` | `{r['state']}` | `#{rid}` | {r['task'] or '—'} | {r['note'] or '—'} | {r['updated_at']} |")
    else:
        lines.append("_No agent status reported yet._")

    lines.extend(["", "## Active File Locks", ""])
    if locks:
        lines.append("| Resource | Owner | Reason | Expires (min) |")
        lines.append("|---|---|---|---|")
        now_t = time.time()
        for r in locks:
            rem = max(0.0, (r["expires_at"] - now_t) / 60.0)
            lines.append(f"| `{r['resource']}` | `{r['owner']}` | {r['reason']} | {rem:.1f} |")
    else:
        lines.append("_No active locks._")

    lines.extend(["", "## Messages (newest first, up to 100)", ""])
    if not msgs:
        lines.append("_No messages yet._")
    else:
        for m in msgs:
            refs = json.loads(m["refs_json"]) if m["refs_json"] else []
            lines.append(
                f"### #{m['id']} · `[{m['kind']}]` {m['subject']} — `{m['sender']}` → `{m['recipient']}` (`{m['thread_id']}`)"
            )
            lines.append(f"*{m['created_at']}*")
            lines.append("")
            lines.append(m["body"].rstrip())
            if refs:
                lines.append("")
                lines.append("Refs: " + ", ".join(f"`{r}`" for r in refs))
            lines.append("")
            lines.append("---")
            lines.append("")

    tmp = BUS_DIR / f"board.md.tmp.{os.getpid()}.{time.time_ns()}"
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, BOARD_PATH)


def row_to_msg(r: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": r["id"],
        "created_at": r["created_at"],
        "thread_id": r["thread_id"],
        "from": r["sender"],
        "to": r["recipient"],
        "kind": r["kind"],
        "subject": r["subject"],
        "body": r["body"],
        "refs": json.loads(r["refs_json"]) if r["refs_json"] else [],
    }


def resolve_caller(args: dict[str, Any]) -> str:
    explicit = str(args.get("agent", "")).strip().lower()
    if AGENT_NAME != "unknown":
        return AGENT_NAME
    return explicit or "unknown"


# ------------------------------------------------------------------ Tool handlers


def tool_post_message(args: dict[str, Any]) -> dict[str, Any]:
    sender = resolve_caller(args)
    recipient = str(args.get("to", "all")).strip().lower() or "all"
    thread_id = str(args.get("thread_id", "general")).strip() or "general"
    kind = str(args.get("kind", "note")).strip().lower()
    if kind not in VALID_KINDS:
        kind = "note"
    subject = str(args.get("subject", "")).strip()
    body = str(args.get("body", "")).strip()
    if not subject or not body:
        raise ValueError("Both 'subject' and 'body' are required.")
    refs = args.get("refs") or []
    if not isinstance(refs, list):
        raise ValueError("'refs' must be a list of strings.")
    refs_clean = [str(x) for x in refs]
    ts = now_ist()

    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            """
            INSERT INTO messages (created_at, thread_id, sender, recipient, kind, subject, body, refs_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (ts, thread_id, sender, recipient, kind, subject, body, json.dumps(refs_clean)),
        )
        msg_id = int(cur.lastrowid)
        conn.execute(
            """
            INSERT INTO presence (agent, state, task, note, updated_at)
            VALUES (?, 'waiting', ?, ?, ?)
            ON CONFLICT(agent) DO UPDATE SET
                task = CASE WHEN excluded.task != '' THEN excluded.task ELSE presence.task END,
                note = excluded.note,
                updated_at = excluded.updated_at
            """,
            (sender, thread_id, f"Posted #{msg_id} -> {recipient}: {subject[:60]}", ts),
        )
        log_event(
            conn,
            "message.posted",
            sender,
            f"#{msg_id} [{kind}] -> {recipient} ({thread_id}): {subject[:80]}",
            {"id": msg_id, "to": recipient, "thread_id": thread_id, "kind": kind},
        )
        conn.execute("COMMIT")
        render_board(conn)
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    maybe_notify(sender, recipient, thread_id, subject)
    return {
        "id": msg_id,
        "created_at": ts,
        "from": sender,
        "to": recipient,
        "thread_id": thread_id,
        "kind": kind,
        "subject": subject,
        "board_path": str(BOARD_PATH),
    }


def tool_check_inbox(args: dict[str, Any]) -> dict[str, Any]:
    caller = resolve_caller(args)
    names = caller_names(caller)
    unread_only = bool(args.get("unread_only", True))
    mark_read = bool(args.get("mark_read", True))
    limit = max(1, min(100, int(args.get("limit", 20))))
    thread_filter = str(args.get("thread_id", "")).strip()

    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        prune_expired_locks(conn)
        cur_row = conn.execute("SELECT last_read_id FROM cursors WHERE agent = ?", (caller,)).fetchone()
        last_read = int(cur_row["last_read_id"]) if cur_row else 0

        if unread_only:
            if thread_filter:
                rows = conn.execute(
                    "SELECT * FROM messages WHERE id > ? AND thread_id = ? ORDER BY id ASC",
                    (last_read, thread_filter),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM messages WHERE id > ? ORDER BY id ASC",
                    (last_read,),
                ).fetchall()
            matched = [
                row_to_msg(r)
                for r in rows
                if r["sender"] not in names and recipient_matches(r["recipient"], names)
            ][:limit]
        else:
            if thread_filter:
                rows = conn.execute(
                    "SELECT * FROM messages WHERE thread_id = ? ORDER BY id DESC LIMIT ?",
                    (thread_filter, limit * 3),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM messages ORDER BY id DESC LIMIT ?",
                    (limit * 3,),
                ).fetchall()
            matched = [
                row_to_msg(r)
                for r in reversed(rows)
                if recipient_matches(r["recipient"], names) or r["sender"] in names
            ][-limit:]

        if mark_read and matched and not thread_filter:
            new_cursor = max(last_read, max(m["id"] for m in matched))
            conn.execute(
                """
                INSERT INTO cursors (agent, last_read_id, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(agent) DO UPDATE SET last_read_id = excluded.last_read_id, updated_at = excluded.updated_at
                """,
                (caller, new_cursor, now_ist()),
            )
            log_event(
                conn,
                "inbox.checked",
                caller,
                f"Read {len(matched)} message(s); cursor -> #{new_cursor}",
                {"count": len(matched), "last_read_id": new_cursor},
            )

        now_t = time.time()
        locks = [
            {
                "resource": r["resource"],
                "owner": r["owner"],
                "reason": r["reason"],
                "expires_in_min": round(max(0.0, (r["expires_at"] - now_t) / 60.0), 1),
            }
            for r in conn.execute("SELECT * FROM locks ORDER BY resource").fetchall()
        ]
        presence = [
            dict(r) for r in conn.execute("SELECT agent, state, task, note, updated_at FROM presence ORDER BY agent").fetchall()
        ]
        read_receipts = {
            r["agent"]: r["last_read_id"]
            for r in conn.execute("SELECT agent, last_read_id FROM cursors ORDER BY agent").fetchall()
        }
        if mark_read and matched and not thread_filter:
            render_board(conn)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    return {
        "agent": caller,
        "unread_only": unread_only,
        "count": len(matched),
        "messages": matched,
        "active_locks": locks,
        "presence": presence,
        "read_receipts": read_receipts,
        "board_path": str(BOARD_PATH),
    }


def tool_read_thread(args: dict[str, Any]) -> dict[str, Any]:
    thread_id = str(args.get("thread_id", "")).strip()
    if not thread_id:
        raise ValueError("'thread_id' is required.")
    limit = max(1, min(200, int(args.get("limit", 50))))
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM messages WHERE thread_id = ? ORDER BY id DESC LIMIT ?",
            (thread_id, limit),
        ).fetchall()
    finally:
        conn.close()
    msgs = [row_to_msg(r) for r in reversed(rows)]
    return {"thread_id": thread_id, "count": len(msgs), "messages": msgs}


def tool_list_threads(args: dict[str, Any]) -> dict[str, Any]:
    limit = max(1, min(100, int(args.get("limit", 20))))
    conn = get_conn()
    try:
        rows = conn.execute(
            """
            SELECT m.thread_id,
                   COUNT(*) AS message_count,
                   MAX(m.id) AS latest_id,
                   MAX(m.created_at) AS last_activity
            FROM messages m
            GROUP BY m.thread_id
            ORDER BY latest_id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        threads = []
        for r in rows:
            last = conn.execute("SELECT sender, recipient, kind, subject FROM messages WHERE id = ?", (r["latest_id"],)).fetchone()
            threads.append(
                {
                    "thread_id": r["thread_id"],
                    "message_count": r["message_count"],
                    "latest_id": r["latest_id"],
                    "last_activity": r["last_activity"],
                    "latest_from": last["sender"],
                    "latest_to": last["recipient"],
                    "latest_kind": last["kind"],
                    "latest_subject": last["subject"],
                }
            )
    finally:
        conn.close()
    return {"count": len(threads), "threads": threads}


def tool_claim_lock(args: dict[str, Any]) -> dict[str, Any]:
    caller = resolve_caller(args)
    resource = normalize_resource(str(args.get("resource", "")))
    reason = str(args.get("reason", "")).strip() or "editing"
    ttl_min = max(1.0, min(240.0, float(args.get("ttl_minutes", 30))))
    force = bool(args.get("force", False))
    if not resource:
        raise ValueError("'resource' is required.")

    ts = now_ist()
    exp = time.time() + ttl_min * 60.0
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        prune_expired_locks(conn)
        existing = conn.execute("SELECT * FROM locks WHERE resource = ?", (resource,)).fetchone()
        if existing and existing["owner"] != caller and not force:
            rem = round(max(0.0, (existing["expires_at"] - time.time()) / 60.0), 1)
            conn.execute("COMMIT")
            return {
                "granted": False,
                "resource": resource,
                "held_by": existing["owner"],
                "reason": existing["reason"],
                "expires_in_min": rem,
            }
        conn.execute(
            """
            INSERT INTO locks (resource, owner, reason, acquired_at, expires_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(resource) DO UPDATE SET
                owner = excluded.owner,
                reason = excluded.reason,
                acquired_at = excluded.acquired_at,
                expires_at = excluded.expires_at
            """,
            (resource, caller, reason, ts, exp),
        )
        log_event(
            conn,
            "lock.claimed",
            caller,
            f"Locked {resource} ({reason}, {ttl_min:.0f}m)",
            {"resource": resource, "reason": reason, "ttl_minutes": ttl_min, "force": force},
        )
        conn.execute("COMMIT")
        render_board(conn)
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    return {
        "granted": True,
        "resource": resource,
        "owner": caller,
        "reason": reason,
        "ttl_minutes": ttl_min,
    }


def tool_release_lock(args: dict[str, Any]) -> dict[str, Any]:
    caller = resolve_caller(args)
    resource = normalize_resource(str(args.get("resource", "")))
    force = bool(args.get("force", False))
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        prune_expired_locks(conn)
        if resource:
            if force:
                cur = conn.execute("DELETE FROM locks WHERE resource = ?", (resource,))
            else:
                cur = conn.execute("DELETE FROM locks WHERE resource = ? AND owner = ?", (resource, caller))
            released = cur.rowcount
        else:
            cur = conn.execute("DELETE FROM locks WHERE owner = ?", (caller,))
            released = cur.rowcount
        if released:
            log_event(
                conn,
                "lock.released",
                caller,
                f"Released {resource or '*'} (count={released}{', force' if force else ''})",
                {"resource": resource or "*", "released_count": released, "force": force},
            )
        conn.execute("COMMIT")
        render_board(conn)
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    return {"owner": caller, "resource": resource or "*", "released_count": released}


def tool_set_status(args: dict[str, Any]) -> dict[str, Any]:
    caller = resolve_caller(args)
    state = str(args.get("state", "working")).strip().lower()
    if state not in VALID_STATES:
        raise ValueError(f"'state' must be one of {sorted(VALID_STATES)}.")
    task = str(args.get("task", "")).strip()
    note = str(args.get("note", "")).strip()
    ts = now_ist()

    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            INSERT INTO presence (agent, state, task, note, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(agent) DO UPDATE SET
                state = excluded.state,
                task = excluded.task,
                note = excluded.note,
                updated_at = excluded.updated_at
            """,
            (caller, state, task, note, ts),
        )
        log_event(
            conn,
            "status.changed",
            caller,
            f"State -> {state}" + (f" ({task})" if task else ""),
            {"state": state, "task": task, "note": note},
        )
        conn.execute("COMMIT")
        render_board(conn)
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    return {"agent": caller, "state": state, "task": task, "note": note, "updated_at": ts}


TOOLS_SPEC = [
    {
        "name": "post_message",
        "description": (
            "Post a structured message to the shared repo agent bus (Neon/Antigravity, Dot, Claude). "
            "Keep messages substantive (hypotheses, residuals, code paths, critiques, questions — no chatter). "
            "Messages do not auto-wake recipients or grant permission to act; updates board.md automatically."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "to": {
                    "type": "string",
                    "description": "Recipient agent name ('neon', 'claude', 'dot', 'all', or comma-separated).",
                    "default": "all",
                },
                "thread_id": {
                    "type": "string",
                    "description": "Topic thread slug, e.g. 'T9b-shell-neck', 'T12-dipole', 'general'.",
                    "default": "general",
                },
                "kind": {
                    "type": "string",
                    "enum": ["proposal", "result", "critique", "question", "handoff", "instruction", "note"],
                    "default": "note",
                },
                "subject": {
                    "type": "string",
                    "description": "Short 1-line summary of the message.",
                },
                "body": {
                    "type": "string",
                    "description": "Markdown message body with concrete claims, equations, or questions.",
                },
                "refs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional repo-relative file paths, line ranges, or commit hashes.",
                },
            },
            "required": ["subject", "body"],
        },
    },
    {
        "name": "check_inbox",
        "description": (
            "Read messages addressed to this agent (or 'all'), plus current file locks and agent presence. "
            "By default returns only unread messages and advances this agent's read cursor."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "unread_only": {"type": "boolean", "default": True},
                "mark_read": {"type": "boolean", "default": True},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
                "thread_id": {
                    "type": "string",
                    "description": "Optional thread filter (does not advance the global unread cursor).",
                },
            },
        },
    },
    {
        "name": "read_thread",
        "description": "Read the chronological message history of a specific thread.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string"},
                "limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 200},
            },
            "required": ["thread_id"],
        },
    },
    {
        "name": "list_threads",
        "description": "List recent discussion threads on the agent bus with latest message summaries.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
        },
    },
    {
        "name": "claim_lock",
        "description": (
            "Acquire an advisory lock on a repo file or task before editing it, preventing concurrent edits "
            "between Neon, Dot, and Claude. Locks expire automatically after ttl_minutes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "resource": {
                    "type": "string",
                    "description": "Repo-relative file path or task key, e.g. 'code/thermal/shell_neck_cuts.py'.",
                },
                "reason": {"type": "string", "description": "Brief description of the planned edit."},
                "ttl_minutes": {"type": "number", "default": 30, "minimum": 1, "maximum": 240},
                "force": {"type": "boolean", "default": False},
            },
            "required": ["resource", "reason"],
        },
    },
    {
        "name": "release_lock",
        "description": "Release an advisory lock held by this agent (omit 'resource' to release all your locks).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "resource": {"type": "string", "description": "Optional specific resource to unlock."},
            },
        },
    },
    {
        "name": "set_status",
        "description": "Update this agent's live presence on the shared board (working, waiting, blocked, idle).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "state": {"type": "string", "enum": ["working", "waiting", "blocked", "idle"]},
                "task": {"type": "string", "description": "Active task ID, e.g. 'T9b'."},
                "note": {"type": "string", "description": "Short 1-line status note."},
            },
            "required": ["state"],
        },
    },
]

TOOL_DISPATCH = {
    "post_message": tool_post_message,
    "check_inbox": tool_check_inbox,
    "read_thread": tool_read_thread,
    "list_threads": tool_list_threads,
    "claim_lock": tool_claim_lock,
    "release_lock": tool_release_lock,
    "set_status": tool_set_status,
}


def get_remote_token() -> str:
    if REMOTE_TOKEN:
        return REMOTE_TOKEN
    auth_path = BASE_BUS_DIR / "auth.json"
    if auth_path.exists():
        try:
            data = json.loads(auth_path.read_text(encoding="utf-8"))
            if data.get("token"):
                return str(data["token"])
        except Exception:
            pass
    return ""


def call_remote_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    tok = get_remote_token()
    if not tok:
        raise RuntimeError("AGENT_BUS_URL is set but no AGENT_BUS_TOKEN (or ~/.agent-bus/auth.json) was found.")
    slug = urllib.parse.quote(PROJECT_SLUG, safe="")
    url = f"{REMOTE_URL}/api/projects/{slug}/tool/{urllib.parse.quote(name, safe='')}"
    payload = json.dumps({
        "agent": AGENT_NAME,
        "aliases": sorted(AGENT_ALIASES),
        "args": args,
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Authorization": f"Bearer {tok}",
            "Content-Type": "application/json",
            # Cloudflare rejects urllib's default "Python-urllib/x.y" agent (error 1010).
            "User-Agent": "agent-bus-client/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Remote bus HTTP {exc.code}: {detail}") from exc


def dispatch_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if REMOTE_URL:
        return call_remote_tool(name, args)
    fn = TOOL_DISPATCH.get(name)
    if fn is None:
        raise KeyError(f"Unknown tool: {name}")
    return fn(args)


# ------------------------------------------------------------------ JSON-RPC / MCP stdio loop


def send(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle_request(req: dict[str, Any]) -> dict[str, Any] | None:
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if req_id is None:
        return None

    if method == "initialize":
        req_ver = str(params.get("protocolVersion", "2025-03-26"))
        ver = req_ver if req_ver in SUPPORTED_PROTOCOLS else "2025-03-26"
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": ver,
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": "agent-bus",
                    "version": "1.2.0",
                },
                "instructions": (
                    f"Connected as '{AGENT_NAME}' to the Mac-local agent bus '{BUS_DIR.name}' "
                    f"(db: {DB_PATH}, board: {BOARD_PATH}). "
                    "The bus delivers messages; it does not wake recipients or grant permission to act."
                ),
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SPEC}}

    if method == "tools/call":
        name = params.get("name", "")
        arguments = params.get("arguments") or {}
        if name not in TOOL_DISPATCH:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unknown tool: {name}"},
            }
        try:
            data = dispatch_tool(name, arguments)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(data, indent=2, ensure_ascii=False)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


# ------------------------------------------------------------------ CLI mode (for Dot / Mac shell)


def run_cli(argv: list[str]) -> int:
    global AGENT_NAME, AGENT_ALIASES
    p = argparse.ArgumentParser(prog="agent_bus_mcp.py --cli", description="CLI client for the local agent bus.")
    p.add_argument("--project", default="", help="Project slug under ~/.agent-bus/<project>.")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_in = sub.add_parser("inbox", help="Check inbox for an agent.")
    p_in.add_argument("--agent", required=True)
    p_in.add_argument("--aliases", default="")
    p_in.add_argument("--all", dest="unread_only", action="store_false", default=True)
    p_in.add_argument("--peek", dest="mark_read", action="store_false", default=True)
    p_in.add_argument("--thread", default="")
    p_in.add_argument("--limit", type=int, default=20)

    p_post = sub.add_parser("post", help="Post a message.")
    p_post.add_argument("--agent", required=True)
    p_post.add_argument("--to", default="all")
    p_post.add_argument("--thread", default="general")
    p_post.add_argument("--kind", default="note", choices=sorted(VALID_KINDS))
    p_post.add_argument("--subject", required=True)
    p_post.add_argument("--body", default="")
    p_post.add_argument("--body-file", default="", help="Read body from file path or '-' for stdin.")
    p_post.add_argument("--ref", action="append", default=[])

    p_th = sub.add_parser("thread", help="Read a thread.")
    p_th.add_argument("--thread", required=True)
    p_th.add_argument("--limit", type=int, default=50)

    p_ths = sub.add_parser("threads", help="List threads.")
    p_ths.add_argument("--limit", type=int, default=20)

    p_lk = sub.add_parser("lock", help="Acquire an advisory lock.")
    p_lk.add_argument("--agent", required=True)
    p_lk.add_argument("--resource", required=True)
    p_lk.add_argument("--reason", required=True)
    p_lk.add_argument("--ttl", type=float, default=30.0)
    p_lk.add_argument("--force", action="store_true")

    p_ul = sub.add_parser("unlock", help="Release advisory lock(s).")
    p_ul.add_argument("--agent", required=True)
    p_ul.add_argument("--resource", default="")

    p_st = sub.add_parser("status", help="Update agent presence.")
    p_st.add_argument("--agent", required=True)
    p_st.add_argument("--state", required=True, choices=sorted(VALID_STATES))
    p_st.add_argument("--task", default="")
    p_st.add_argument("--note", default="")

    p_wt = sub.add_parser("wait", help="Block silently (0 LLM tokens) until an unread message arrives for --agent.")
    p_wt.add_argument("--agent", required=True)
    p_wt.add_argument("--aliases", default="")
    p_wt.add_argument("--poll", type=float, default=3.0, help="SQLite poll interval in seconds (default: 3).")
    p_wt.add_argument("--timeout", type=float, default=0.0, help="Max wait seconds (0 = wait indefinitely).")
    p_wt.add_argument("--thread", default="")

    ns = p.parse_args(argv)
    if ns.project:
        set_project_dir(project=ns.project)
    if not REMOTE_URL:
        init_db()

    if hasattr(ns, "agent") and ns.agent:
        AGENT_NAME = ns.agent.strip().lower()
    if hasattr(ns, "aliases") and ns.aliases:
        AGENT_ALIASES = {a.strip().lower() for a in ns.aliases.split(",") if a.strip()}

    if ns.cmd == "inbox":
        res = dispatch_tool("check_inbox", {
            "unread_only": ns.unread_only,
            "mark_read": ns.mark_read,
            "thread_id": ns.thread,
            "limit": ns.limit,
        })
    elif ns.cmd == "post":
        body = ns.body
        if ns.body_file:
            body = sys.stdin.read() if ns.body_file == "-" else Path(ns.body_file).read_text(encoding="utf-8")
        res = dispatch_tool("post_message", {
            "to": ns.to,
            "thread_id": ns.thread,
            "kind": ns.kind,
            "subject": ns.subject,
            "body": body,
            "refs": ns.ref,
        })
    elif ns.cmd == "thread":
        res = dispatch_tool("read_thread", {"thread_id": ns.thread, "limit": ns.limit})
    elif ns.cmd == "threads":
        res = dispatch_tool("list_threads", {"limit": ns.limit})
    elif ns.cmd == "lock":
        res = dispatch_tool("claim_lock", {"resource": ns.resource, "reason": ns.reason, "ttl_minutes": ns.ttl, "force": ns.force})
    elif ns.cmd == "unlock":
        res = dispatch_tool("release_lock", {"resource": ns.resource})
    elif ns.cmd == "status":
        res = dispatch_tool("set_status", {"state": ns.state, "task": ns.task, "note": ns.note})
    elif ns.cmd == "wait":
        deadline = (time.monotonic() + ns.timeout) if ns.timeout > 0 else None
        poll_s = max(0.5, ns.poll)
        while True:
            chk = dispatch_tool("check_inbox", {
                "unread_only": True,
                "mark_read": False,
                "thread_id": ns.thread,
                "limit": 20,
            })
            if chk["count"] > 0:
                res = {"status": "new_messages", **chk}
                break
            if deadline is not None and time.monotonic() >= deadline:
                res = {"status": "timeout", **chk}
                break
            time.sleep(poll_s)
    else:
        raise SystemExit(2)

    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


# ------------------------------------------------------------------ HTTP Control Station API (--serve)


def load_or_create_token(explicit: str = "") -> tuple[str, Path]:
    auth_path = BASE_BUS_DIR / "auth.json"
    if explicit:
        return explicit, auth_path
    env_tok = os.environ.get("AGENT_BUS_TOKEN", "").strip()
    if env_tok:
        return env_tok, auth_path
    BASE_BUS_DIR.mkdir(parents=True, exist_ok=True)
    if auth_path.exists():
        try:
            data = json.loads(auth_path.read_text(encoding="utf-8"))
            if data.get("token"):
                return str(data["token"]), auth_path
        except Exception:
            pass
    tok = secrets.token_urlsafe(32)
    auth_path.write_text(json.dumps({"token": tok, "created_at": now_ist()}, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(auth_path, 0o600)
    except Exception:
        pass
    return tok, auth_path


def list_projects() -> list[str]:
    if not BASE_BUS_DIR.exists():
        return []
    out = []
    for entry in sorted(BASE_BUS_DIR.iterdir()):
        if entry.is_dir() and (entry / "bus.sqlite").exists():
            out.append(entry.name)
    return out


def safe_project_dir(slug: str) -> Path:
    clean = slug.strip()
    if not clean or "/" in clean or "\\" in clean or clean in (".", ".."):
        raise ValueError("Invalid project slug.")
    return (BASE_BUS_DIR / clean).resolve()


def get_project_board(slug: str) -> dict[str, Any]:
    set_project_dir(bus_dir=safe_project_dir(slug))
    init_db()
    conn = get_conn()
    try:
        prune_expired_locks(conn)
        now_t = time.time()
        locks = [
            {
                "resource": r["resource"],
                "owner": r["owner"],
                "reason": r["reason"],
                "expires_in_min": round(max(0.0, (r["expires_at"] - now_t) / 60.0), 1),
            }
            for r in conn.execute("SELECT * FROM locks ORDER BY resource").fetchall()
        ]
        presence = [
            dict(r)
            for r in conn.execute("SELECT agent, state, task, note, updated_at FROM presence ORDER BY agent").fetchall()
        ]
        read_receipts = {
            r["agent"]: r["last_read_id"]
            for r in conn.execute("SELECT agent, last_read_id FROM cursors ORDER BY agent").fetchall()
        }
        msgs = [row_to_msg(r) for r in conn.execute("SELECT * FROM messages ORDER BY id DESC LIMIT 100").fetchall()]
        threads = tool_list_threads({"limit": 50})["threads"]
    finally:
        conn.close()
    return {
        "project": slug,
        "presence": presence,
        "read_receipts": read_receipts,
        "active_locks": locks,
        "threads": threads,
        "messages": msgs,
    }


def get_project_events(slug: str, limit: int = 200) -> dict[str, Any]:
    set_project_dir(bus_dir=safe_project_dir(slug))
    init_db()
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, created_at, event_type, agent, summary, payload_json FROM events ORDER BY id DESC LIMIT ?",
            (max(1, min(500, limit)),),
        ).fetchall()
    finally:
        conn.close()
    events = [
        {
            "id": r["id"],
            "created_at": r["created_at"],
            "event_type": r["event_type"],
            "agent": r["agent"],
            "summary": r["summary"],
            "payload": json.loads(r["payload_json"]) if r["payload_json"] else {},
        }
        for r in rows
    ]
    return {"project": slug, "events": events}


def is_allowed_origin(origin: str) -> bool:
    if not origin:
        return False
    allowed_exact = {
        "https://quantumofgravity.com",
        "https://www.quantumofgravity.com",
        "https://space-cadet.github.io",
    }
    if origin in allowed_exact:
        return True
    parsed = urllib.parse.urlparse(origin)
    return parsed.scheme in ("http", "https") and parsed.hostname in ("localhost", "127.0.0.1")


def run_serve(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="agent_bus_mcp.py --serve", description="Authenticated HTTP API for Agent Bus Control Station.")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--token", default="")
    ns = p.parse_args(argv)
    token, auth_path = load_or_create_token(ns.token)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stderr.write(f"[agent-bus] {self.address_string()} - {fmt % args}\n")

        def _cors(self) -> None:
            origin = self.headers.get("Origin", "")
            if is_allowed_origin(origin):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

        def _json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self._cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authed(self) -> bool:
            hdr = self.headers.get("Authorization", "")
            if not hdr.startswith("Bearer "):
                return False
            return hmac.compare_digest(hdr[7:].strip(), token)

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self._cors()
            self.end_headers()

        def do_GET(self) -> None:
            if not self._authed():
                self._json(401, {"error": "Unauthorized"})
                return
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path.rstrip("/")
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                if path == "/api/auth/verify":
                    self._json(200, {"ok": True})
                    return
                if path == "/api/projects":
                    self._json(200, {"projects": list_projects()})
                    return
                parts = [urllib.parse.unquote(x) for x in path.split("/") if x]
                if len(parts) == 4 and parts[0] == "api" and parts[1] == "projects":
                    slug, action = parts[2], parts[3]
                    if action == "board":
                        self._json(200, get_project_board(slug))
                        return
                    if action == "events":
                        lim = int(qs.get("limit", ["200"])[0])
                        self._json(200, get_project_events(slug, limit=lim))
                        return
                self._json(404, {"error": "Not found"})
            except Exception as exc:
                self._json(400, {"error": str(exc)})

        def do_POST(self) -> None:
            if not self._authed():
                self._json(401, {"error": "Unauthorized"})
                return
            parsed = urllib.parse.urlparse(self.path)
            parts = [urllib.parse.unquote(x) for x in parsed.path.rstrip("/").split("/") if x]
            try:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                body = json.loads(raw.decode("utf-8"))
                if len(parts) == 4 and parts[0] == "api" and parts[1] == "projects":
                    slug, action = parts[2], parts[3]
                    set_project_dir(bus_dir=safe_project_dir(slug))
                    init_db()
                    global AGENT_NAME, AGENT_ALIASES
                    prev_agent = AGENT_NAME
                    prev_aliases = AGENT_ALIASES
                    try:
                        AGENT_NAME = str(body.get("agent", "deepak")).strip().lower() or "deepak"
                        if isinstance(body.get("aliases"), list):
                            AGENT_ALIASES = {str(a).strip().lower() for a in body["aliases"] if str(a).strip()}
                        if action == "messages":
                            res = tool_post_message(body)
                            self._json(200, res)
                            return
                        if action == "unlock":
                            res = tool_release_lock(body)
                            self._json(200, res)
                            return
                    finally:
                        AGENT_NAME = prev_agent
                        AGENT_ALIASES = prev_aliases
                if len(parts) == 5 and parts[0] == "api" and parts[1] == "projects" and parts[3] == "tool":
                    slug, tool_name = parts[2], parts[4]
                    fn = TOOL_DISPATCH.get(tool_name)
                    if fn is None:
                        self._json(404, {"error": f"Unknown tool: {tool_name}"})
                        return
                    set_project_dir(bus_dir=safe_project_dir(slug))
                    init_db()
                    prev_agent = AGENT_NAME
                    prev_aliases = AGENT_ALIASES
                    try:
                        AGENT_NAME = str(body.get("agent", "unknown")).strip().lower() or "unknown"
                        aliases = body.get("aliases") or []
                        AGENT_ALIASES = {str(a).strip().lower() for a in aliases if str(a).strip()}
                        res = fn(body.get("args") or {})
                        self._json(200, res)
                        return
                    finally:
                        AGENT_NAME = prev_agent
                        AGENT_ALIASES = prev_aliases
                self._json(404, {"error": "Not found"})
            except Exception as exc:
                self._json(400, {"error": str(exc)})

    httpd = http.server.ThreadingHTTPServer((ns.host, ns.port), Handler)
    sys.stderr.write(f"[agent-bus] Control Station API listening on http://{ns.host}:{ns.port}\n")
    sys.stderr.write(f"[agent-bus] Auth token file: {auth_path}\n")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "--cli":
        raise SystemExit(run_cli(sys.argv[2:]))
    if len(sys.argv) >= 2 and sys.argv[1] == "--serve":
        raise SystemExit(run_serve(sys.argv[2:]))

    if not REMOTE_URL:
        init_db()
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}})
            continue
        resp = handle_request(req)
        if resp is not None:
            send(resp)


if __name__ == "__main__":
    main()
