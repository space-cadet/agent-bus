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
import contextlib
import contextvars
import datetime
import hashlib
import hmac
import http.cookies
import http.server
import json
import os
import platform
import re
import secrets
import select
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterator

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
VALID_SESSION_STATES = {"working", "waiting", "blocked", "paused", "ended"}
VALID_SESSION_ACTIONS = {"nudge", "pause", "resume", "stop", "clear"}
ATTENTION_KINDS = {"question", "handoff", "critique"}
SESSION_STALE_SEC = 600.0
AGENT_ONLINE_SEC = 900.0
NON_AGENT_NAMES = {"", "unknown", "admin", "session", "deepak"}
SESSION_COOKIE_NAME = "agentbus_session"
SESSION_TTL_SEC = 30 * 24 * 3600
PAIR_CODE_TTL_SEC = 600.0
PAIR_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{3,80}$")
HUB_DIR = Path(__file__).resolve().parent / "hub"
HUB_VERSION = "2.0.0"

_CTX_BUS_DIR: contextvars.ContextVar[Path | None] = contextvars.ContextVar("agent_bus_dir", default=None)
_CTX_AGENT_NAME: contextvars.ContextVar[str | None] = contextvars.ContextVar("agent_bus_agent", default=None)
_CTX_AGENT_ALIASES: contextvars.ContextVar[set[str] | None] = contextvars.ContextVar("agent_bus_aliases", default=None)


def cur_bus_dir() -> Path:
    return _CTX_BUS_DIR.get() or BUS_DIR


def cur_project_slug() -> str:
    d = _CTX_BUS_DIR.get()
    return d.name if d is not None else PROJECT_SLUG


def cur_db_path() -> Path:
    d = _CTX_BUS_DIR.get()
    return (d / "bus.sqlite") if d is not None else DB_PATH


def cur_board_path() -> Path:
    d = _CTX_BUS_DIR.get()
    return (d / "board.md") if d is not None else BOARD_PATH


def cur_agent_name() -> str:
    a = _CTX_AGENT_NAME.get()
    return a if a is not None else AGENT_NAME


def cur_agent_aliases() -> set[str]:
    a = _CTX_AGENT_ALIASES.get()
    return a if a is not None else AGENT_ALIASES


@contextlib.contextmanager
def scoped_context(
    bus_dir: Path | None = None,
    agent: str | None = None,
    aliases: set[str] | None = None,
) -> Iterator[None]:
    tokens = []
    if bus_dir is not None:
        tokens.append((_CTX_BUS_DIR, _CTX_BUS_DIR.set(bus_dir.expanduser().resolve())))
    if agent is not None:
        tokens.append((_CTX_AGENT_NAME, _CTX_AGENT_NAME.set(agent.strip().lower() or "unknown")))
    if aliases is not None:
        tokens.append((_CTX_AGENT_ALIASES, _CTX_AGENT_ALIASES.set({a.strip().lower() for a in aliases if a.strip()})))
    try:
        yield
    finally:
        for var, tok in reversed(tokens):
            var.reset(tok)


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


_INIT_DB_LOCK = threading.Lock()
_INITIALIZED_DBS: set[str] = set()


def get_conn() -> sqlite3.Connection:
    bdir = cur_bus_dir()
    db_path = cur_db_path()
    bdir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def init_db() -> None:
    db_path = cur_db_path()
    key = str(db_path)
    if key in _INITIALIZED_DBS and db_path.is_file():
        return
    with _INIT_DB_LOCK:
        if key in _INITIALIZED_DBS and db_path.is_file():
            return
        conn = get_conn()
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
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

            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                agent TEXT NOT NULL,
                label TEXT NOT NULL DEFAULT '',
                host TEXT NOT NULL DEFAULT '',
                state TEXT NOT NULL DEFAULT 'working',
                task TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '',
                needs_input INTEGER NOT NULL DEFAULT 0,
                pending_action TEXT NOT NULL DEFAULT '',
                pending_note TEXT NOT NULL DEFAULT '',
                started_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_heartbeat REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_sessions_state ON sessions(state, last_heartbeat DESC);
            """
            )
            _INITIALIZED_DBS.add(key)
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
    if caller == cur_agent_name():
        names |= cur_agent_aliases()
    if extra_aliases:
        names |= extra_aliases
    return names


MENTION_RE = re.compile(r"(?:^|(?<=\s))@([a-z][a-z0-9_-]{1,31})\b", re.IGNORECASE)


def extract_mentions(text: str) -> list[str]:
    seen: list[str] = []
    for m in MENTION_RE.finditer(text or ""):
        name = m.group(1).lower()
        if name not in seen:
            seen.append(name)
    return seen


def recipient_matches(recipient: str, names: set[str], body: str = "") -> bool:
    targets = {t.strip().lower() for t in recipient.split(",") if t.strip()}
    if "all" in targets or bool(targets & names):
        return True
    if body:
        mentions = set(extract_mentions(body))
        if "all" in mentions or bool(mentions & names):
            return True
    return False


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

    bdir = cur_bus_dir()
    db_path = cur_db_path()
    board_path = cur_board_path()
    lines: list[str] = [
        f"# Agent Bus Board (`{bdir.name}`)",
        "",
        f"*Updated: {now_ist()} · Auto-generated mirror of `{db_path}` (do not edit manually)*",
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

    bdir = cur_bus_dir()
    board_path = cur_board_path()
    tmp = bdir / f"board.md.tmp.{os.getpid()}.{time.time_ns()}"
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, board_path)


def row_to_msg(r: sqlite3.Row) -> dict[str, Any]:
    body = r["body"]
    return {
        "id": r["id"],
        "created_at": r["created_at"],
        "thread_id": r["thread_id"],
        "from": r["sender"],
        "to": r["recipient"],
        "kind": r["kind"],
        "subject": r["subject"],
        "body": body,
        "mentions": extract_mentions(body),
        "refs": json.loads(r["refs_json"]) if r["refs_json"] else [],
    }


def resolve_caller(args: dict[str, Any]) -> str:
    explicit = str(args.get("agent", "")).strip().lower()
    active = cur_agent_name()
    if active != "unknown":
        return active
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
    mentions = extract_mentions(body)
    if recipient == "all" and mentions:
        # Auto-narrow "all" only when explicit known-style @mentions (other than sender/all) are present.
        if "all" not in mentions:
            known = {a["agent"] for a in _agents_dir().snapshot()} | {"deepak", "neon", "claude", "codex", "dot"}
            routed = [m for m in mentions if m in known and m != sender]
            if routed:
                recipient = ",".join(routed)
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
        "mentions": mentions,
        "board_path": str(cur_board_path()),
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
                if r["sender"] not in names and recipient_matches(r["recipient"], names, r["body"])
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
                if recipient_matches(r["recipient"], names, r["body"]) or r["sender"] in names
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
        "board_path": str(cur_board_path()),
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


def row_to_session(r: sqlite3.Row, now_t: float | None = None) -> dict[str, Any]:
    ref_t = time.time() if now_t is None else now_t
    age_sec = max(0.0, ref_t - float(r["last_heartbeat"] or 0.0))
    state = str(r["state"])
    stale = state not in ("ended", "paused") and age_sec > SESSION_STALE_SEC
    return {
        "session_id": r["session_id"],
        "agent": r["agent"],
        "label": r["label"],
        "host": r["host"],
        "state": state,
        "task": r["task"],
        "summary": r["summary"],
        "needs_input": bool(r["needs_input"]),
        "pending_action": r["pending_action"],
        "pending_note": r["pending_note"],
        "started_at": r["started_at"],
        "updated_at": r["updated_at"],
        "last_heartbeat": float(r["last_heartbeat"]),
        "age_sec": round(age_sec, 1),
        "stale": stale,
    }


def tool_heartbeat_session(args: dict[str, Any]) -> dict[str, Any]:
    caller = resolve_caller(args)
    session_id = str(args.get("session_id", "")).strip()
    if not session_id:
        raise ValueError("'session_id' is required.")
    if len(session_id) > 100 or "/" in session_id or "\\" in session_id:
        raise ValueError("Invalid 'session_id'.")
    state = str(args.get("state", "working")).strip().lower()
    if state not in VALID_SESSION_STATES:
        raise ValueError(f"'state' must be one of {sorted(VALID_SESSION_STATES)}.")
    label = str(args.get("label", "")).strip()[:120]
    host = str(args.get("host", "")).strip()[:80]
    task = str(args.get("task", "")).strip()[:120]
    summary = str(args.get("summary", "")).strip()[:400]
    needs_input = 1 if bool(args.get("needs_input", False)) or state == "blocked" else 0
    ack_action = bool(args.get("ack_action", False))
    ts = now_ist()
    now_t = time.time()

    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
        if existing and existing["agent"] != caller:
            raise PermissionError("Session belongs to another agent")
        pending_action = existing["pending_action"] if existing else ""
        pending_note = existing["pending_note"] if existing else ""
        if existing:
            next_label = label or existing["label"]
            next_host = host or existing["host"]
            next_task = task if "task" in args else existing["task"]
            next_summary = summary if "summary" in args else existing["summary"]
            next_pending_action = "" if ack_action else existing["pending_action"]
            next_pending_note = "" if ack_action else existing["pending_note"]
            conn.execute(
                """
                UPDATE sessions
                SET agent = ?, label = ?, host = ?, state = ?, task = ?, summary = ?,
                    needs_input = ?, pending_action = ?, pending_note = ?,
                    updated_at = ?, last_heartbeat = ?
                WHERE session_id = ?
                """,
                (
                    caller,
                    next_label,
                    next_host,
                    state,
                    next_task,
                    next_summary,
                    needs_input,
                    next_pending_action,
                    next_pending_note,
                    ts,
                    now_t,
                    session_id,
                ),
            )
            changed = (
                existing["state"] != state
                or bool(existing["needs_input"]) != bool(needs_input)
                or (ack_action and bool(existing["pending_action"]))
            )
        else:
            conn.execute(
                """
                INSERT INTO sessions (
                    session_id, agent, label, host, state, task, summary,
                    needs_input, pending_action, pending_note,
                    started_at, updated_at, last_heartbeat
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', '', ?, ?, ?)
                """,
                (session_id, caller, label, host, state, task, summary, needs_input, ts, ts, now_t),
            )
            changed = True

        # Keep agent presence aligned with latest non-ended session heartbeat.
        if state in VALID_STATES or state == "paused":
            pres_state = "waiting" if state == "paused" else state
            conn.execute(
                """
                INSERT INTO presence (agent, state, task, note, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(agent) DO UPDATE SET
                    state = excluded.state,
                    task = CASE WHEN excluded.task != '' THEN excluded.task ELSE presence.task END,
                    note = CASE WHEN excluded.note != '' THEN excluded.note ELSE presence.note END,
                    updated_at = excluded.updated_at
                """,
                (caller, pres_state, task, summary or f"Session {session_id}: {state}", ts),
            )
        if changed:
            log_event(
                conn,
                "session.updated",
                caller,
                f"Session {session_id} -> {state}" + (" [needs input]" if needs_input else ""),
                {"session_id": session_id, "state": state, "needs_input": bool(needs_input), "task": task},
            )
        row = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    out = row_to_session(row, now_t)
    if ack_action and pending_action:
        out["acked_action"] = pending_action
        out["acked_note"] = pending_note
    return out


def tool_list_sessions(args: dict[str, Any]) -> dict[str, Any]:
    include_ended = bool(args.get("include_ended", False))
    limit = max(1, min(100, int(args.get("limit", 50))))
    now_t = time.time()
    conn = get_conn()
    try:
        if include_ended:
            rows = conn.execute(
                "SELECT * FROM sessions ORDER BY last_heartbeat DESC LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM sessions WHERE state != 'ended' ORDER BY last_heartbeat DESC LIMIT ?",
                (limit,),
            ).fetchall()
    finally:
        conn.close()
    sessions = [row_to_session(r, now_t) for r in rows]
    return {"count": len(sessions), "sessions": sessions}


def control_session(
    session_id: str,
    action: str,
    note: str = "",
    actor: str = "deepak",
    thread_id: str = "",
) -> dict[str, Any]:
    act = action.strip().lower()
    if act not in VALID_SESSION_ACTIONS:
        raise ValueError(f"'action' must be one of {sorted(VALID_SESSION_ACTIONS)}.")
    clean_note = note.strip()[:500]
    ts = now_ist()
    now_t = time.time()

    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
        if not existing:
            conn.execute("ROLLBACK")
            raise LookupError(f"Session not found: {session_id}")
        next_state = existing["state"]
        next_needs_input = int(existing["needs_input"])
        pending_action = "" if act == "clear" else act
        pending_note = "" if act == "clear" else clean_note
        if act == "pause":
            next_state = "paused"
        elif act == "resume":
            if next_state in ("paused", "blocked"):
                next_state = "working"
            next_needs_input = 0
        elif act == "stop":
            next_state = "ended"
            next_needs_input = 0
        elif act == "clear":
            next_needs_input = 0
            if next_state == "blocked":
                next_state = "waiting"

        conn.execute(
            """
            UPDATE sessions
            SET state = ?, needs_input = ?, pending_action = ?, pending_note = ?, updated_at = ?
            WHERE session_id = ?
            """,
            (next_state, next_needs_input, pending_action, pending_note, ts, session_id),
        )
        log_event(
            conn,
            "session.controlled",
            actor,
            f"Session {session_id}: {act}" + (f" ({clean_note[:80]})" if clean_note else ""),
            {"session_id": session_id, "agent": existing["agent"], "action": act, "note": clean_note},
        )
        row = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    posted_msg = None
    if clean_note and act in ("nudge", "pause", "resume", "stop"):
        with scoped_context(agent=actor):
            posted_msg = tool_post_message(
                {
                    "to": existing["agent"],
                    "thread_id": thread_id.strip() or existing["task"] or f"session-{session_id}",
                    "kind": "instruction",
                    "subject": f"[{act}] Session {existing['label'] or session_id}",
                    "body": clean_note,
                }
            )
    out = row_to_session(row, now_t)
    if posted_msg:
        out["message_id"] = posted_msg["id"]
    return out


TOOLS_SPEC = [
    {
        "name": "post_message",
        "description": (
            "Post a direct or broadcast message to another agent or user on the bus (e.g. to='claude', "
            "'codex', 'neon', 'dot', 'deepak', 'all', or comma-separated). Supports @agent mentions in body: "
            "mentioned agents always receive the message in their inbox, and leaving 'to' as 'all' auto-routes "
            "to known @mentioned agents. Updates board.md automatically."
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
    {
        "name": "heartbeat_session",
        "description": (
            "Register or refresh an ongoing agent session (state, host, label, task, summary, needs_input). "
            "Returns any queued control action ('nudge', 'pause', 'resume', 'stop') from the Hub or Android app."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "Stable identifier for this session."},
                "state": {"type": "string", "enum": ["working", "waiting", "blocked", "paused", "ended"]},
                "label": {"type": "string", "description": "Human-friendly session title."},
                "host": {"type": "string", "description": "Machine running this session."},
                "task": {"type": "string", "description": "Active task or thread ID."},
                "summary": {"type": "string", "description": "Short progress summary."},
                "needs_input": {"type": "boolean", "default": False},
                "ack_action": {"type": "boolean", "default": False, "description": "Clear queued pending_action after reading."},
            },
            "required": ["session_id", "state"],
        },
    },
    {
        "name": "list_sessions",
        "description": "List ongoing (or all recent) agent sessions on a project bus.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_ended": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 100},
            },
        },
    },
]

# Every project-scoped MCP tool accepts an optional per-call `project` slug so a
# single global MCP connection works across all projects without hardcoding one.
for _spec in TOOLS_SPEC:
    _props = _spec.setdefault("inputSchema", {}).setdefault("properties", {})
    _props.setdefault(
        "project",
        {
            "type": "string",
            "description": "Optional project slug (defaults to AGENT_BUS_PROJECT or 'default'). Use list_projects/get_overview to discover all projects.",
        },
    )

def build_help_payload(topic: str = "") -> dict[str, Any]:
    t = (topic or "").strip().lower()
    sections: dict[str, Any] = {
        "quickstart": (
            "Agent Bus is a multi-project, pull-based communication and session-control bus. "
            "Messages do not auto-wake idle LLM agents; check your inbox on task start and before handoffs."
        ),
        "projects": {
            "summary": "One global MCP connection covers all projects. Never assume a hardcoded default project.",
            "tools": ["list_projects()", "get_overview(viewer='deepak')"],
            "note": "Every project-scoped tool accepts optional `project` (auto-creates a new SQLite bus on first write).",
        },
        "mentions": {
            "summary": "Direct agent-to-agent DMs and @mentions are both supported.",
            "rules": [
                "Use `to='claude'`, `to='codex'`, `to='neon'`, `to='dot'`, `to='deepak'`, comma-separated lists, or `to='all'`.",
                "Any `@agent` mention in `body` delivers the message to that agent's inbox even if `to` names someone else (CC behavior).",
                "If `to` is `'all'` and `body` mentions known agents without `@all`, `to` auto-routes to those agents.",
            ],
        },
        "sessions": {
            "summary": "Report ongoing work so you appear in the Control Hub, Android app, and widget.",
            "call": "heartbeat_session(project='<slug>', session_id='<stable-id>', state='working|waiting|blocked|paused|ended', label='...', host='...', task='...', summary='...', needs_input=false, ack_action=true)",
            "control": "If `heartbeat_session` returns `acked_action` (`nudge`, `pause`, `resume`, `stop`), obey it before continuing.",
        },
        "locks": {
            "summary": "Use TTL-expiring advisory locks to prevent concurrent edits on shared files.",
            "tools": ["claim_lock(project, resource, reason, ttl_minutes=30)", "release_lock(project, resource='')"],
        },
        "cli": {
            "wait_example": "AGENT_BUS_URL=https://quantumofgravity.com/agent-bus-api python3 agent_bus_mcp.py --cli --project <slug> wait --agent <name> --poll 5",
            "commands": ["inbox", "post", "thread", "threads", "lock", "unlock", "status", "sessions", "session-heartbeat", "session-control", "wait", "help"],
        },
        "examples": {
            "dm": {"tool": "post_message", "args": {"project": "timesarrow", "to": "claude", "thread_id": "T36", "kind": "question", "subject": "Check bound", "body": "Hi @claude — please verify eq. (4.2)."}},
            "inbox": {"tool": "check_inbox", "args": {"project": "timesarrow", "unread_only": True, "mark_read": True}},
            "heartbeat": {"tool": "heartbeat_session", "args": {"project": "timesarrow", "session_id": "codex-1", "state": "working", "label": "T36 check", "summary": "Running verification", "ack_action": True}},
        },
        "tools": [
            {"name": s["name"], "description": s.get("description", ""), "required": s.get("inputSchema", {}).get("required", [])}
            for s in TOOLS_SPEC
        ],
    }
    if t and t != "all":
        if t not in sections:
            return {"error": f"Unknown help topic: {t}", "available_topics": sorted(sections.keys())}
        return {"version": HUB_VERSION, "topic": t, t: sections[t]}
    return {"version": HUB_VERSION, "available_topics": sorted(sections.keys()), **sections}


GLOBAL_TOOLS_SPEC = [
    {
        "name": "get_help",
        "description": "Return the Agent Bus playbook: all tools, global multi-project usage, @mention/DM routing rules, session heartbeat/control protocol, locks, CLI wait mode, and examples.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "topic": {
                    "type": "string",
                    "description": "Optional topic: quickstart, projects, mentions, sessions, locks, cli, examples, tools, or all.",
                },
            },
        },
    },
    {
        "name": "list_projects",
        "description": "List all project buses available on the Agent Bus server.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_overview",
        "description": "Cross-project overview: active/blocked/needs-input sessions, unread counts, attention queue, and recent unread messages across all projects.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "viewer": {
                    "type": "string",
                    "description": "Optional viewer agent name for unread calculation (defaults to caller or 'deepak').",
                },
            },
        },
    },
]
TOOLS_SPEC.extend(GLOBAL_TOOLS_SPEC)

TOOL_DISPATCH = {
    "post_message": tool_post_message,
    "check_inbox": tool_check_inbox,
    "read_thread": tool_read_thread,
    "list_threads": tool_list_threads,
    "claim_lock": tool_claim_lock,
    "release_lock": tool_release_lock,
    "set_status": tool_set_status,
    "heartbeat_session": tool_heartbeat_session,
    "list_sessions": tool_list_sessions,
}
GLOBAL_TOOLS = {"get_help", "list_projects", "get_overview"}


def get_remote_token() -> str:
    # Explicit file references allow credential rotation without restarting clients.
    explicit_file = os.environ.get("AGENT_BUS_TOKEN_FILE", "").strip()
    if explicit_file:
        data = json.loads(Path(explicit_file).expanduser().read_text(encoding="utf-8"))
        token = str(data.get("token", "")).strip()
        if not token:
            raise ValueError("AGENT_BUS_TOKEN_FILE contains no token")
        return token
    if REMOTE_TOKEN:
        return REMOTE_TOKEN
    agent = cur_agent_name()
    if re.fullmatch(r"[a-z][a-z0-9._-]{0,79}", agent):
        agent_path = BASE_BUS_DIR / "credentials" / f"{agent}.json"
        if agent_path.exists():
            data = json.loads(agent_path.read_text(encoding="utf-8"))
            token = str(data.get("token", "")).strip()
            if not token:
                raise ValueError("Agent credential file contains no token")
            return token
    auth_path = BASE_BUS_DIR / "auth.json"
    if auth_path.exists():
        try:
            data = json.loads(auth_path.read_text(encoding="utf-8"))
            if data.get("token"):
                return str(data["token"])
        except Exception:
            pass
    return ""


class AgentDirectory:
    """Global auto-presence tracker recording when each agent last called the bus."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> dict[str, dict[str, Any]]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save(self, data: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.parent / f".agents.tmp.{os.getpid()}.{time.time_ns()}"
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def touch(self, agent: str, action: str, project: str = "") -> None:
        clean = (agent or "").strip().lower()
        if clean in NON_AGENT_NAMES:
            return
        now_t = time.time()
        ts = now_ist()
        with self._lock:
            data = self._load()
            prev = data.get(clean) or {}
            # Throttle disk writes to at most once every 5s per agent unless action/project changed.
            if (
                prev.get("last_action") == action
                and prev.get("last_project", "") == project
                and now_t - float(prev.get("last_seen_ts") or 0.0) < 5.0
            ):
                return
            data[clean] = {
                "agent": clean,
                "last_seen_at": ts,
                "last_seen_ts": now_t,
                "last_action": action,
                "last_project": project,
            }
            self._save(data)

    def snapshot(self) -> list[dict[str, Any]]:
        now_t = time.time()
        with self._lock:
            data = self._load()
        out = []
        for entry in data.values():
            age_sec = max(0.0, now_t - float(entry.get("last_seen_ts") or 0.0))
            out.append({
                "agent": entry.get("agent", ""),
                "last_seen_at": entry.get("last_seen_at", ""),
                "last_seen_ts": float(entry.get("last_seen_ts") or 0.0),
                "age_sec": round(age_sec, 1),
                "online": age_sec <= AGENT_ONLINE_SEC,
                "last_action": entry.get("last_action", ""),
                "last_project": entry.get("last_project", ""),
            })
        out.sort(key=lambda x: (-int(x["online"]), x["age_sec"], x["agent"]))
        return out


def _agents_dir() -> AgentDirectory:
    return AgentDirectory(BASE_BUS_DIR / "agents.json")


def call_remote_get(path: str) -> dict[str, Any]:
    tok = get_remote_token()
    if not tok:
        raise RuntimeError("AGENT_BUS_URL is set but no AGENT_BUS_TOKEN (or ~/.agent-bus/auth.json) was found.")
    sep = "&" if "?" in path else "?"
    agent = cur_agent_name()
    full_path = f"{path}{sep}agent={urllib.parse.quote(agent, safe='')}" if agent not in NON_AGENT_NAMES else path
    req = urllib.request.Request(
        f"{REMOTE_URL}{full_path}",
        headers={
            "Authorization": f"Bearer {tok}",
            "User-Agent": "agent-bus-client/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Remote bus HTTP {exc.code}: {detail}") from exc


def call_remote_tool(name: str, args: dict[str, Any], project: str | None = None) -> dict[str, Any]:
    tok = get_remote_token()
    if not tok:
        raise RuntimeError("AGENT_BUS_URL is set but no AGENT_BUS_TOKEN (or ~/.agent-bus/auth.json) was found.")
    slug = urllib.parse.quote((project or cur_project_slug()).strip() or "default", safe="")
    url = f"{REMOTE_URL}/api/projects/{slug}/tool/{urllib.parse.quote(name, safe='')}"
    payload = json.dumps({
        "agent": cur_agent_name(),
        "aliases": sorted(cur_agent_aliases()),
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
    call_args = dict(args or {})
    if name == "get_help":
        return build_help_payload(str(call_args.get("topic", "")))
    if name == "list_projects":
        if REMOTE_URL:
            return call_remote_get("/api/projects")
        _agents_dir().touch(cur_agent_name(), "list_projects")
        return {"projects": list_projects()}
    if name == "get_overview":
        viewer = str(call_args.get("viewer", "")).strip() or cur_agent_name()
        if viewer == "unknown":
            viewer = "deepak"
        if REMOTE_URL:
            return call_remote_get(f"/api/overview?viewer={urllib.parse.quote(viewer, safe='')}")
        _agents_dir().touch(cur_agent_name(), "get_overview")
        return get_overview(viewer=viewer)

    explicit_project = str(call_args.pop("project", "") or "").strip()
    target_project = explicit_project or cur_project_slug()
    if REMOTE_URL:
        return call_remote_tool(name, call_args, project=target_project)
    fn = TOOL_DISPATCH.get(name)
    if fn is None:
        raise KeyError(f"Unknown tool: {name}")
    _agents_dir().touch(cur_agent_name(), name, target_project)
    if explicit_project:
        with scoped_context(bus_dir=safe_project_dir(target_project)):
            init_db()
            return fn(call_args)
    return fn(call_args)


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
                    "version": HUB_VERSION,
                },
                "instructions": (
                    f"Connected as '{cur_agent_name()}' to the multi-project Agent Bus (v{HUB_VERSION}). "
                    "Call get_help() for the full usage playbook, list_projects or get_overview to see all projects, "
                    "and pass optional 'project' on any tool call. Direct DMs and @mentions are supported; "
                    "the bus does not auto-wake idle recipients."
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
        if name not in TOOL_DISPATCH and name not in GLOBAL_TOOLS:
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

    p_sh = sub.add_parser("session-heartbeat", help="Register or update an ongoing agent session.")
    p_sh.add_argument("--agent", required=True)
    p_sh.add_argument("--session-id", required=True)
    p_sh.add_argument("--state", default="working", choices=sorted(VALID_SESSION_STATES))
    p_sh.add_argument("--label", default="")
    p_sh.add_argument("--host", default=platform.node().split(".")[0])
    p_sh.add_argument("--task", default="")
    p_sh.add_argument("--summary", default="")
    p_sh.add_argument("--needs-input", action="store_true")
    p_sh.add_argument("--ack", action="store_true")

    p_sl = sub.add_parser("sessions", help="List ongoing agent sessions.")
    p_sl.add_argument("--include-ended", action="store_true")
    p_sl.add_argument("--limit", type=int, default=50)

    p_sc = sub.add_parser("session-control", help="Send a control action to a session.")
    p_sc.add_argument("--agent", default="deepak")
    p_sc.add_argument("--session-id", required=True)
    p_sc.add_argument("--action", required=True, choices=sorted(VALID_SESSION_ACTIONS))
    p_sc.add_argument("--note", default="")
    p_sc.add_argument("--thread", default="")

    p_wt = sub.add_parser("wait", help="Block silently (0 LLM tokens) until an unread message arrives for --agent.")
    p_wt.add_argument("--agent", required=True)
    p_wt.add_argument("--aliases", default="")
    p_wt.add_argument("--poll", type=float, default=3.0, help="SQLite poll interval in seconds (default: 3).")
    p_wt.add_argument("--timeout", type=float, default=0.0, help="Max wait seconds (0 = wait indefinitely).")
    p_wt.add_argument("--thread", default="")
    p_wt.add_argument("--after-id", type=int, help="Watch a thread after this message ID, independently of read receipts.")

    p_hp = sub.add_parser("help", help="Show the full Agent Bus usage playbook and tool reference.")
    p_hp.add_argument("--topic", default="", help="Optional topic: quickstart, projects, mentions, sessions, locks, cli, examples, tools.")

    ns = p.parse_args(argv)
    if ns.cmd == "help":
        print(json.dumps(build_help_payload(ns.topic), indent=2, ensure_ascii=False))
        return 0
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
    elif ns.cmd == "session-heartbeat":
        res = dispatch_tool("heartbeat_session", {
            "session_id": ns.session_id,
            "state": ns.state,
            "label": ns.label,
            "host": ns.host,
            "task": ns.task,
            "summary": ns.summary,
            "needs_input": ns.needs_input,
            "ack_action": ns.ack,
        })
    elif ns.cmd == "sessions":
        res = dispatch_tool("list_sessions", {"include_ended": ns.include_ended, "limit": ns.limit})
    elif ns.cmd == "session-control":
        if REMOTE_URL:
            tok = get_remote_token()
            if not tok:
                raise RuntimeError("AGENT_BUS_URL is set but no token was found.")
            slug = urllib.parse.quote(cur_project_slug(), safe="")
            sid = urllib.parse.quote(ns.session_id, safe="")
            url = f"{REMOTE_URL}/api/projects/{slug}/sessions/{sid}/control"
            req = urllib.request.Request(
                url,
                data=json.dumps({
                    "agent": ns.agent,
                    "action": ns.action,
                    "note": ns.note,
                    "thread_id": ns.thread,
                }).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {tok}",
                    "Content-Type": "application/json",
                    "User-Agent": "agent-bus-client/1.0",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15.0) as resp:
                res = json.loads(resp.read().decode("utf-8"))
        else:
            res = control_session(ns.session_id, ns.action, note=ns.note, actor=ns.agent, thread_id=ns.thread)
    elif ns.cmd == "wait":
        deadline = (time.monotonic() + ns.timeout) if ns.timeout > 0 else None
        poll_s = max(0.5, ns.poll)
        if ns.after_id is not None and (not ns.thread.strip() or ns.after_id < 0):
            p.error("--after-id requires a nonnegative ID and --thread")
        names = caller_names(cur_agent_name())
        while True:
            if ns.after_id is None:
                chk = dispatch_tool("check_inbox", {
                    "unread_only": True, "mark_read": False,
                    "thread_id": ns.thread, "limit": 20,
                })
            else:
                # Works against existing v2 servers without advancing the shared inbox.
                rows = dispatch_tool("read_thread", {"thread_id": ns.thread, "limit": 200})["messages"]
                if len(rows) == 200 and rows[0]["id"] > ns.after_id + 1:
                    raise SystemExit("Thread history may be truncated. Reconcile before advancing --after-id.")
                incoming = [
                    m for m in rows if m["id"] > ns.after_id and m["from"] not in names
                    and recipient_matches(m["to"], names, m["body"])
                ]
                chk = {"count": len(incoming), "messages": incoming}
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


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def sign_session(token: str, issued_at: int) -> str:
    payload = str(issued_at)
    sig = hmac.new(token.encode("utf-8"), f"agentbus-session:{payload}".encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session_cookie(token: str, cookie_header: str) -> bool:
    if not cookie_header:
        return False
    jar = http.cookies.SimpleCookie()
    try:
        jar.load(cookie_header)
    except Exception:
        return False
    morsel = jar.get(SESSION_COOKIE_NAME)
    if not morsel or "." not in morsel.value:
        return False
    issued_s, sig = morsel.value.split(".", 1)
    try:
        issued_at = int(issued_s)
    except ValueError:
        return False
    now_s = int(time.time())
    if issued_at > now_s + 300 or (now_s - issued_at) > SESSION_TTL_SEC:
        return False
    expected = sign_session(token, issued_at).split(".", 1)[1]
    return hmac.compare_digest(sig, expected)


def build_session_cookie(value: str, max_age: int, secure: bool) -> str:
    parts = [
        f"{SESSION_COOKIE_NAME}={value}",
        "Path=/",
        f"Max-Age={max_age}",
        "HttpOnly",
        "SameSite=Strict",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


class PairingCodes:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._codes: dict[str, float] = {}
        self._failures: list[float] = []

    def _prune(self, now_t: float) -> None:
        self._codes = {k: exp for k, exp in self._codes.items() if exp > now_t}
        self._failures = [t for t in self._failures if now_t - t < PAIR_CODE_TTL_SEC]

    def create(self) -> tuple[str, float]:
        with self._lock:
            now_t = time.time()
            self._prune(now_t)
            code = "".join(secrets.choice(PAIR_CODE_ALPHABET) for _ in range(8))
            exp = now_t + PAIR_CODE_TTL_SEC
            self._codes[code] = exp
            return code, exp

    def locked(self) -> bool:
        with self._lock:
            self._prune(time.time())
            return len(self._failures) >= 20

    def consume(self, raw_code: str) -> bool:
        clean = raw_code.strip().upper().replace("-", "").replace(" ", "")
        with self._lock:
            now_t = time.time()
            self._prune(now_t)
            if len(self._failures) >= 20:
                return False
            exp = self._codes.pop(clean, None)
            if exp is not None and exp > now_t:
                return True
            self._failures.append(now_t)
            return False


class DeviceRegistry:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save(self, devices: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.parent / f".devices.tmp.{os.getpid()}.{time.time_ns()}"
        tmp.write_text(json.dumps(devices, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except Exception:
            pass
        os.replace(tmp, self.path)

    def register(self, device_id: str, name: str, platform_name: str, version: str) -> tuple[dict[str, Any], str]:
        clean_id = device_id.strip()
        if not DEVICE_ID_RE.match(clean_id):
            raise ValueError("Invalid device id.")
        raw_key = secrets.token_urlsafe(32)
        ts = now_ist()
        rec = {
            "id": clean_id,
            "name": (name.strip() or clean_id)[:80],
            "platform": (platform_name.strip() or "unknown")[:40],
            "version": version.strip()[:80],
            "created_at": ts,
            "last_seen_at": ts,
            "key_hash": sha256_hex(raw_key),
        }
        with self._lock:
            devices = [d for d in self._load() if d.get("id") != clean_id]
            devices.append(rec)
            self._save(devices)
        return self._public(rec), raw_key

    def verify_key(self, raw_key: str) -> str | None:
        if not raw_key:
            return None
        digest = sha256_hex(raw_key)
        with self._lock:
            devices = self._load()
            for d in devices:
                if hmac.compare_digest(str(d.get("key_hash", "")), digest):
                    d["last_seen_at"] = now_ist()
                    self._save(devices)
                    return str(d.get("id", ""))
        return None

    def list_public(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._public(d) for d in self._load()]

    def remove(self, device_id: str) -> bool:
        with self._lock:
            devices = self._load()
            kept = [d for d in devices if d.get("id") != device_id]
            if len(kept) == len(devices):
                return False
            self._save(kept)
            return True

    @staticmethod
    def _public(d: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": d.get("id", ""),
            "name": d.get("name", ""),
            "platform": d.get("platform", ""),
            "version": d.get("version", ""),
            "created_at": d.get("created_at", ""),
            "last_seen_at": d.get("last_seen_at", ""),
        }


class AgentTokenRegistry(DeviceRegistry):
    """Revocable sender-bound credentials; raw tokens are returned only at creation."""

    def register_agent(self, agent: str, name: str = "") -> tuple[dict[str, Any], str]:
        agent = agent.strip().lower()
        if not re.fullmatch(r"[a-z][a-z0-9._-]{0,79}", agent) or agent in NON_AGENT_NAMES | {"all"}:
            raise ValueError("Use an agent name such as codex, neon or claude.")
        raw = secrets.token_urlsafe(32)
        rec = {"id": secrets.token_hex(12), "agent": agent,
               "name": (name.strip() or agent)[:80], "created_at": now_ist(),
               "key_hash": sha256_hex(raw)}
        with self._lock:
            records = self._load()
            records.append(rec)
            self._save(records)
        return self._public(rec), raw

    def identity(self, raw: str) -> str | None:
        digest = sha256_hex(raw)
        with self._lock:
            for rec in self._load():
                if hmac.compare_digest(str(rec.get("key_hash", "")), digest):
                    return rec["agent"]
        return None

    @staticmethod
    def _public(rec: dict[str, Any]) -> dict[str, Any]:
        return {key: rec.get(key, "") for key in ("id", "agent", "name", "created_at")}


class HubNotifier:
    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._version = 0
        self._last_event: dict[str, Any] = {}

    def bump(self, event_type: str, project: str = "") -> None:
        with self._cond:
            self._version += 1
            self._last_event = {"version": self._version, "type": event_type, "project": project, "at": now_ist()}
            self._cond.notify_all()

    def wait_after(self, version: int, timeout: float = 15.0) -> tuple[int, dict[str, Any] | None]:
        with self._cond:
            if self._version == version:
                self._cond.wait(timeout=timeout)
            if self._version != version:
                return self._version, dict(self._last_event)
            return version, None


def try_generate_qr_svg(data: str) -> str | None:
    try:
        import qrcode  # type: ignore
        import qrcode.image.svg  # type: ignore
        import io
        img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage)
        buf = io.BytesIO()
        img.save(buf)
        return buf.getvalue().decode("utf-8")
    except Exception:
        pass
    qrencode = shutil.which("qrencode")
    if qrencode:
        try:
            proc = subprocess.run(
                [qrencode, "-t", "SVG", "-m", "2", "-o", "-", data],
                capture_output=True,
                text=True,
                timeout=3.0,
                check=True,
            )
            return proc.stdout
        except Exception:
            pass
    return None


def get_project_board(slug: str) -> dict[str, Any]:
    with scoped_context(bus_dir=safe_project_dir(slug)):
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
            sessions = [
                row_to_session(r, now_t)
                for r in conn.execute("SELECT * FROM sessions WHERE state != 'ended' ORDER BY last_heartbeat DESC LIMIT 50").fetchall()
            ]
        finally:
            conn.close()
        threads = tool_list_threads({"limit": 50})["threads"]
    return {
        "project": slug,
        "presence": presence,
        "read_receipts": read_receipts,
        "active_locks": locks,
        "sessions": sessions,
        "threads": threads,
        "messages": msgs,
    }


def get_project_events(slug: str, limit: int = 200) -> dict[str, Any]:
    with scoped_context(bus_dir=safe_project_dir(slug)):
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


def get_overview(viewer: str = "deepak") -> dict[str, Any]:
    now_t = time.time()
    viewer_l = viewer.strip().lower() or "deepak"
    projects_out: list[dict[str, Any]] = []
    all_sessions: list[dict[str, Any]] = []
    attention: list[dict[str, Any]] = []
    unread_messages: list[dict[str, Any]] = []
    totals = {
        "projects": 0,
        "active_sessions": 0,
        "blocked_sessions": 0,
        "needs_input": 0,
        "unread": 0,
        "active_locks": 0,
    }

    for slug in list_projects():
        with scoped_context(bus_dir=safe_project_dir(slug)):
            init_db()
            conn = get_conn()
            try:
                prune_expired_locks(conn)
                cur_row = conn.execute("SELECT last_read_id FROM cursors WHERE agent = ?", (viewer_l,)).fetchone()
                last_read = int(cur_row["last_read_id"]) if cur_row else 0
                unread_rows = conn.execute(
                    "SELECT * FROM messages WHERE id > ? ORDER BY id DESC LIMIT 100",
                    (last_read,),
                ).fetchall()
                unread_for_viewer = [
                    row_to_msg(r)
                    for r in unread_rows
                    if r["sender"] != viewer_l and recipient_matches(r["recipient"], {viewer_l}, r["body"])
                ]
                latest_row = conn.execute("SELECT * FROM messages ORDER BY id DESC LIMIT 1").fetchone()
                lock_count = int(conn.execute("SELECT COUNT(*) FROM locks").fetchone()[0])
                sess_rows = conn.execute(
                    "SELECT * FROM sessions WHERE state != 'ended' ORDER BY last_heartbeat DESC LIMIT 50"
                ).fetchall()
                pres_rows = conn.execute(
                    "SELECT agent, state, task, note, updated_at FROM presence ORDER BY agent"
                ).fetchall()
            finally:
                conn.close()

        sessions = []
        blocked_count = 0
        needs_input_count = 0
        for r in sess_rows:
            s = row_to_session(r, now_t)
            s["project"] = slug
            sessions.append(s)
            all_sessions.append(s)
            if s["state"] == "blocked":
                blocked_count += 1
            if s["needs_input"]:
                needs_input_count += 1
            if s["state"] == "blocked" or s["needs_input"]:
                attention.append({
                    "type": "session",
                    "severity": "blocked" if s["state"] == "blocked" else "needs_input",
                    "project": slug,
                    "agent": s["agent"],
                    "session_id": s["session_id"],
                    "title": s["label"] or s["session_id"],
                    "detail": s["summary"] or s["task"] or s["state"],
                    "updated_at": s["updated_at"],
                })

        for m in unread_for_viewer[:20]:
            unread_messages.append({
                "project": slug,
                "id": m["id"],
                "thread_id": m["thread_id"],
                "from": m["from"],
                "to": m["to"],
                "kind": m["kind"],
                "subject": m["subject"],
                "body": m["body"][:180],
                "created_at": m["created_at"],
            })
            if m["kind"] in ATTENTION_KINDS:
                attention.append({
                    "type": "message",
                    "severity": m["kind"],
                    "project": slug,
                    "agent": m["from"],
                    "thread_id": m["thread_id"],
                    "message_id": m["id"],
                    "title": m["subject"],
                    "detail": m["body"][:180],
                    "updated_at": m["created_at"],
                })

        totals["projects"] += 1
        totals["active_sessions"] += len(sessions)
        totals["blocked_sessions"] += blocked_count
        totals["needs_input"] += needs_input_count
        totals["unread"] += len(unread_for_viewer)
        totals["active_locks"] += lock_count

        projects_out.append({
            "slug": slug,
            "unread": len(unread_for_viewer),
            "needs_input": needs_input_count,
            "blocked": blocked_count,
            "active_sessions": len(sessions),
            "active_locks": lock_count,
            "presence": [dict(p) for p in pres_rows],
            "latest_message": row_to_msg(latest_row) if latest_row else None,
        })

    def sess_sort_key(s: dict[str, Any]) -> tuple[int, int, int, float]:
        prio = 0 if s["state"] == "blocked" else 1 if s["needs_input"] else 2 if not s["stale"] else 3
        return (prio, 0 if s["state"] == "working" else 1, 0 if not s["stale"] else 1, -s["last_heartbeat"])

    all_sessions.sort(key=sess_sort_key)
    attention.sort(key=lambda a: (0 if a["severity"] == "blocked" else 1 if a["severity"] == "needs_input" else 2, a["updated_at"]))
    unread_messages.sort(key=lambda m: (m["created_at"], m["id"]), reverse=True)

    # Merge auto-presence directory with any agents already recorded in sessions or project presence.
    known_agents: dict[str, dict[str, Any]] = {
        a["agent"]: dict(a) for a in _agents_dir().snapshot()
    }
    def _merge_agent(agent: str, updated_at: str, action: str, project: str, ts_override: float | None = None) -> None:
        clean = (agent or "").strip().lower()
        if clean in NON_AGENT_NAMES:
            return
        ts_val = ts_override
        if ts_val is None and updated_at:
            try:
                ts_val = datetime.datetime.fromisoformat(updated_at).timestamp()
            except Exception:
                ts_val = 0.0
        ts_val = float(ts_val or 0.0)
        cur = known_agents.get(clean)
        if cur is None or ts_val > float(cur.get("last_seen_ts") or 0.0):
            age_sec = max(0.0, now_t - ts_val) if ts_val > 0 else 999999.0
            known_agents[clean] = {
                "agent": clean,
                "last_seen_at": updated_at,
                "last_seen_ts": ts_val,
                "age_sec": round(age_sec, 1),
                "online": age_sec <= AGENT_ONLINE_SEC,
                "last_action": action,
                "last_project": project,
            }

    for s in all_sessions:
        _merge_agent(s["agent"], s["updated_at"], f"session:{s['state']}", s["project"], ts_override=s["last_heartbeat"])
    for p in projects_out:
        for pr in p.get("presence") or []:
            _merge_agent(pr.get("agent", ""), pr.get("updated_at", ""), f"status:{pr.get('state', '')}", p["slug"])

    connected_agents = sorted(
        known_agents.values(),
        key=lambda x: (-int(x["online"]), x["age_sec"], x["agent"]),
    )
    return {
        "generated_at": now_ist(),
        "version": HUB_VERSION,
        "counts": totals,
        "projects": projects_out,
        "sessions": all_sessions[:50],
        "connected_agents": connected_agents,
        "attention": attention[:40],
        "unread_messages": unread_messages[:30],
    }


def _read_dotmail_cooldown(base_dir: Path, min_interval_sec: int = 31 * 60) -> dict[str, Any] | None:
    """Return a content-free wake-cooldown quota item from dotmail wake-state.json."""
    state_path = base_dir / "dotmail" / "wake-state.json"
    if not state_path.is_file():
        return None
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        last_sent = float(data.get("last_sent") or 0.0)
    except (OSError, ValueError, TypeError):
        return None
    if last_sent <= 0:
        return {
            "label": "Email wake cooldown",
            "window_mins": int(min_interval_sec // 60),
            "used_percent": 0.0,
            "status": "ready",
            "remaining": "Ready",
        }
    now = time.time()
    elapsed = max(0.0, now - last_sent)
    if elapsed >= min_interval_sec:
        return {
            "label": "Email wake cooldown",
            "window_mins": int(min_interval_sec // 60),
            "used_percent": 0.0,
            "status": "ready",
            "remaining": "Ready",
        }
    remaining_sec = int(round(min_interval_sec - elapsed))
    pct = round(min(100.0, (remaining_sec / float(min_interval_sec)) * 100.0), 1)
    return {
        "label": "Email wake cooldown",
        "window_mins": int(min_interval_sec // 60),
        "used_percent": pct,
        "resets_at": last_sent + min_interval_sec,
        "status": "cooldown",
        "remaining": f"{max(1, (remaining_sec + 59) // 60)}m cooldown",
    }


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


STATIC_MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}


def run_serve(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="agent_bus_mcp.py --serve", description="Authenticated HTTP API & Control Hub for Agent Bus.")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--token", default="")
    p.add_argument("--public-url", default=os.environ.get("AGENT_BUS_PUBLIC_URL", "").strip().rstrip("/"))
    ns = p.parse_args(argv)
    token, auth_path = load_or_create_token(ns.token)
    public_url = ns.public_url.rstrip("/")
    pairing = PairingCodes()
    devices = DeviceRegistry(BASE_BUS_DIR / "devices.json")
    agent_tokens = AgentTokenRegistry(BASE_BUS_DIR / "agent-tokens.json")
    agents_dir = AgentDirectory(BASE_BUS_DIR / "agents.json")
    notifier = HubNotifier()
    from agent_bus_router import Router
    router = Router(BASE_BUS_DIR, list_projects(), extract_mentions)

    def sync_after_post(slug):
        # The message has already committed. A routing failure must not make
        # the caller repost it. Board reads and streams retry from the cursor.
        try:
            router.sync(slug)
        except (sqlite3.Error, OSError, ValueError) as error:
            sys.stderr.write(f"[agent-bus] routing deferred: {error}\n")

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stderr.write(f"[agent-bus] {self.address_string()} - {fmt % args}\n")

        def _cors(self) -> None:
            origin = self.headers.get("Origin", "")
            if is_allowed_origin(origin):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-Agent-Bus-Hub")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")

        def _security_headers(self) -> None:
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")

        def _json(self, status: int, payload: dict[str, Any], extra_headers: list[tuple[str, str]] | None = None) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self._cors()
            self._security_headers()
            if extra_headers:
                for k, v in extra_headers:
                    self.send_header(k, v)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _serve_file(self, rel_name: str, no_store: bool = False) -> None:
            if not HUB_DIR.exists():
                self._json(404, {"error": "Hub UI assets not found"})
                return
            target = (HUB_DIR / rel_name).resolve()
            if target.parent != HUB_DIR.resolve() or not target.is_file():
                self._json(404, {"error": "Not found"})
                return
            data = target.read_bytes()
            ctype = STATIC_MIME.get(target.suffix.lower(), "application/octet-stream")
            self.send_response(200)
            self._security_headers()
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store" if no_store else "public, max-age=300")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _read_json(self, max_bytes: int = 256 * 1024) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length > max_bytes:
                raise ValueError("Payload too large.")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object.")
            return data

        def _is_https(self) -> bool:
            proto = self.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
            return proto == "https" or public_url.startswith("https://")

        def _auth_role(self, mutating: bool = False) -> tuple[str | None, str]:
            hdr = self.headers.get("Authorization", "")
            if hdr.startswith("Bearer "):
                bearer = hdr[7:].strip()
                if hmac.compare_digest(bearer, token):
                    return "admin", "admin"
                identity = agent_tokens.identity(bearer)
                if identity:
                    return "agent", identity
                dev_id = devices.verify_key(bearer)
                if dev_id:
                    return "device", dev_id
                return None, ""
            if verify_session_cookie(token, self.headers.get("Cookie", "")):
                if mutating and "x-agent-bus-hub" not in {k.lower() for k in self.headers.keys()}:
                    return None, ""
                return "admin", "session"
            return None, ""

        def _base_server_url(self) -> str:
            if public_url:
                return public_url
            scheme = "https" if self._is_https() else "http"
            host = self.headers.get("Host", f"127.0.0.1:{ns.port}")
            return f"{scheme}://{host}"

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self._cors()
            self.end_headers()

        def _instance_key(self):
            auth = self.headers.get("Authorization", "")
            return auth[7:].strip() if auth.startswith("Bearer ") else ""

        def _stream(self, iid, once=False):
            if not router.authenticate(iid, self._instance_key()):
                self._json(401, {"error": "Invalid instance credential"})
                return
            self.send_response(200)
            self._security_headers()
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                self.wfile.write(b"event: ready\ndata: {}\n\n")
                self.wfile.flush()
                version = notifier._version
                until = time.monotonic() + 300
                while time.monotonic() < until:
                    # Detect client disconnect before claiming a new delivery so we
                    # never lease work onto a closed SSE socket.
                    try:
                        readable, _, _ = select.select([self.connection], [], [], 0)
                        if readable:
                            peek = self.connection.recv(1, socket.MSG_PEEK)
                            if not peek:
                                return
                    except OSError:
                        return
                    cancellations = router.pop_cancellations(iid)
                    for cancel_ev in cancellations:
                        self.wfile.write(
                            f"event: cancel\ndata: {json.dumps(cancel_ev)}\n\n".encode()
                        )
                        self.wfile.flush()
                    event = router.claim(iid)
                    if event:
                        try:
                            self.wfile.write(
                                f"event: activate\ndata: {json.dumps(event)}\n\n".encode()
                            )
                            self.wfile.flush()
                        except (BrokenPipeError, ConnectionResetError, OSError):
                            router.release_lease(event["delivery_id"], event["lease_id"])
                            return
                        notifier.bump("delivery.updated", event["project"])
                        if once:
                            return
                        continue
                    if once:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        return
                    version, ev = notifier.wait_after(version, timeout=10)
                    if ev is None:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

        def do_PATCH(self):
            role, identity = self._auth_role(mutating=True)
            if not role:
                self._json(401, {"error": "Unauthorized"})
                return
            if role == "agent":
                self._json(403, {"error": "Human control access required"})
                return
            path = urllib.parse.urlparse(self.path).path.rstrip("/")
            match = re.fullmatch(r"/api/projects/([^/]+)/threads/([^/]+)/policy", path)
            if match:
                try:
                    project, room = map(urllib.parse.unquote, match.groups())
                    result = router.room(project, room, self._read_json())
                    notifier.bump("policy.updated", project)
                    self._json(200, result)
                except (TypeError, ValueError) as exc:
                    self._json(400, {"error": str(exc)})
                return
            proj_match = re.fullmatch(r"/api/projects/([^/]+)", path)
            if proj_match:
                try:
                    slug = urllib.parse.unquote(proj_match.group(1))
                    result = router.update_project(slug, self._read_json())
                    notifier.bump("project.updated", slug)
                    self._json(200, result)
                except LookupError as exc:
                    self._json(404, {"error": str(exc)})
                except (TypeError, ValueError) as exc:
                    self._json(400, {"error": str(exc)})
                return
            self._json(404, {"error": "Not found"})

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            qs = urllib.parse.parse_qs(parsed.query)

            stream = re.fullmatch(r"/api/instances/([^/]+)/stream", path)
            if stream:
                once_flag = qs.get("once", [""])[0] in ("1", "true", "yes")
                self._stream(urllib.parse.unquote(stream[1]), once=once_flag)
                return

            host_cmd_next = re.fullmatch(r"/api/hosts/([^/]+)/commands/next", path)
            if host_cmd_next:
                hid = urllib.parse.unquote(host_cmd_next[1])
                key = self._instance_key()
                if not router.authenticate_host(hid, key):
                    self._json(401, {"error": "Unauthorized"})
                    return
                try:
                    wait_sec = max(0.0, min(25.0, float(qs.get("wait", ["18"])[0])))
                except ValueError:
                    wait_sec = 18.0
                deadline = time.monotonic() + wait_sec
                ver = notifier._version
                cmd = router.claim_host_command(hid)
                while cmd is None and time.monotonic() < deadline:
                    rem = max(0.1, min(3.0, deadline - time.monotonic()))
                    ver, _ = notifier.wait_after(ver, timeout=rem)
                    cmd = router.claim_host_command(hid)
                self._json(200, {"command": cmd})
                return

            # Static hub pages & assets
            if path in ("/", "/hub", "/index.html"):
                role, _ = self._auth_role(mutating=False)
                self._serve_file("index.html" if role else "login.html", no_store=True)
                return
            if path == "/login.html":
                self._serve_file("login.html", no_store=True)
                return
            if path in ("/hub.css", "/hub.js", "/manifest.json", "/icon.svg"):
                self._serve_file(path.lstrip("/"))
                return
            if path == "/api/server-info":
                self._json(200, {
                    "name": "Agent Bus Hub",
                    "version": HUB_VERSION,
                    "public_url": self._base_server_url(),
                    "pairing_enabled": True,
                })
                return

            role, identity = self._auth_role(mutating=False)
            if not role:
                self._json(401, {"error": "Unauthorized", "login": True})
                return

            if role == "agent":
                for field in ("agent", "viewer"):
                    if field in qs and any(v.strip().lower() != identity for v in qs[field]):
                        self._json(403, {"error": "Token is bound to " + identity})
                        return
                qs["agent"] = [identity]
                qs["viewer"] = [identity]

            try:
                if path == "/api/agent-tokens":
                    if role != "admin":
                        self._json(403, {"error": "Admin access required"})
                        return
                    self._json(200, {"tokens": agent_tokens.list_public()})
                    return
                policy = re.fullmatch(r"/api/projects/([^/]+)/threads/([^/]+)/policy",path)
                if policy:
                    self._json(200,router.room(*map(urllib.parse.unquote,policy.groups())))
                    return
                if path == "/api/auth/verify":
                    self._json(200, {"ok": True, "role": role})
                    return
                if path == "/api/projects":
                    caller = qs.get("agent", [""])[0].strip()
                    if caller:
                        agents_dir.touch(caller, "list_projects")
                    self._json(200, {"projects": list_projects()})
                    return
                if path == "/api/catalog":
                    self._json(200, router.catalog())
                    return
                if path == "/api/app-chats":
                    if role == "agent":
                        self._json(403, {"error": "Human control access required"})
                        return
                    hid = qs.get("host", [""])[0].strip() or None
                    self._json(200, {"hosts": router.get_host_app_chats(hid)})
                    return
                host_cmd_get = re.fullmatch(r"/api/host-commands/([0-9]+)", path)
                if host_cmd_get:
                    if role == "agent":
                        self._json(403, {"error": "Human control access required"})
                        return
                    cmd = router.get_host_command(int(host_cmd_get[1]))
                    if not cmd:
                        self._json(404, {"error": "Command not found"})
                        return
                    self._json(200, cmd)
                    return
                if path == "/api/overview":
                    caller = qs.get("agent", [""])[0].strip()
                    if caller:
                        agents_dir.touch(caller, "get_overview")
                    viewer = qs.get("viewer", ["deepak"])[0]
                    ov = get_overview(viewer=viewer)
                    cat = router.catalog()
                    removed_slugs = router.removed_projects()
                    reg_map = {p["slug"]: p for p in cat["projects"]}
                    disc_map = {}
                    for d in cat["discovered"]:
                        cur = disc_map.get(d["slug"])
                        if cur is None or (d.get("available") and not cur.get("available")):
                            disc_map[d["slug"]] = d
                    if removed_slugs:
                        ov["projects"] = [p for p in ov["projects"] if p["slug"] not in removed_slugs]
                        ov["sessions"] = [s for s in ov["sessions"] if s.get("project") not in removed_slugs]
                        ov["attention"] = [a for a in ov["attention"] if a.get("project") not in removed_slugs]
                        ov["unread_messages"] = [m for m in ov["unread_messages"] if m.get("project") not in removed_slugs]
                        ov["counts"]["projects"] = len(ov["projects"])
                        ov["counts"]["active_sessions"] = len(ov["sessions"])
                        ov["counts"]["unread"] = sum(int(p.get("unread") or 0) for p in ov["projects"])
                        ov["counts"]["active_locks"] = sum(int(p.get("active_locks") or 0) for p in ov["projects"])
                    for p in ov["projects"]:
                        meta = reg_map.get(p["slug"])
                        if meta:
                            p.update(
                                {
                                    "title": meta["title"],
                                    "host": meta["host"],
                                    "kind": meta["kind"],
                                    "archived": meta["archived"],
                                    "default_team": meta["default_team"],
                                    "workspace_auth": meta["workspace_auth"],
                                    "effective_workspace_auth": meta.get("effective_workspace_auth", meta["workspace_auth"]),
                                    "auth_epoch": meta.get("auth_epoch", 1),
                                    "available": meta["available"],
                                    "host_online": meta["host_online"],
                                    "max_mode": meta.get("max_mode", "read_only"),
                                    "indicators": meta["indicators"],
                                    "registered": True,
                                }
                            )
                        else:
                            dm = disc_map.get(p["slug"])
                            p.setdefault("title", p["slug"])
                            p.setdefault("registered", False)
                            if dm:
                                p.update(
                                    {
                                        "host": dm["host"],
                                        "kind": "workspace",
                                        "available": bool(dm.get("available")),
                                        "host_online": bool(dm.get("host_online")),
                                        "max_mode": dm.get("max_mode", "read_only"),
                                        "indicators": dm.get("indicators") or {},
                                    }
                                )
                    instances_out = router.instances()
                    dotmail_cooldown = _read_dotmail_cooldown(BASE_BUS_DIR)
                    if dotmail_cooldown:
                        for inst in instances_out:
                            wake = (inst.get("capabilities") or {}).get("wake_mode")
                            if wake == "email":
                                tel = dict(inst.get("telemetry") or {})
                                existing_q = [
                                    q for q in (tel.get("quotas") or [])
                                    if isinstance(q, dict) and q.get("label") != "Email wake cooldown"
                                ]
                                existing_q.insert(0, dotmail_cooldown)
                                tel["quotas"] = existing_q[:10]
                                tel.setdefault("quota_source", "dotmail_cooldown")
                                tel.setdefault("quota_updated_at", time.time())
                                tel.setdefault("updated_at", time.time())
                                inst["telemetry"] = tel
                    self._json(
                        200,
                        dict(
                            ov,
                            instances=instances_out,
                            active_deliveries=router.active_deliveries(),
                            queued_by_agent=router.queued_counts_by_agent(),
                            hosts=cat["hosts"],
                            discovered_count=len(cat["discovered"]),
                        ),
                    )
                    return
                if path == "/api/devices":
                    if role != "admin":
                        self._json(403, {"error": "Admin access required"})
                        return
                    self._json(200, {"devices": devices.list_public()})
                    return
                if path == "/api/events/stream":
                    self.send_response(200)
                    self._cors()
                    self._security_headers()
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.send_header("X-Accel-Buffering", "no")
                    self.end_headers()
                    ver = notifier._version
                    self.wfile.write(f"event: ready\ndata: {json.dumps({'version': ver})}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    started = time.monotonic()
                    try:
                        while time.monotonic() - started < 300.0:
                            ver, ev = notifier.wait_after(ver, timeout=15.0)
                            if ev is None:
                                self.wfile.write(b": keepalive\n\n")
                            else:
                                self.wfile.write(f"event: update\ndata: {json.dumps(ev)}\n\n".encode("utf-8"))
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    return

                parts = [urllib.parse.unquote(x) for x in path.split("/") if x]
                if len(parts) == 4 and parts[0] == "api" and parts[1] == "projects":
                    slug, action = parts[2], parts[3]
                    if action == "board":
                        self._json(200, router.board(get_project_board(slug)))
                        return
                    if action == "events":
                        lim = int(qs.get("limit", ["200"])[0])
                        self._json(200, get_project_events(slug, limit=lim))
                        return
                    if action == "sessions":
                        inc = qs.get("include_ended", ["0"])[0] in ("1", "true", "yes")
                        with scoped_context(bus_dir=safe_project_dir(slug)):
                            init_db()
                            self._json(200, {"project": slug, **tool_list_sessions({"include_ended": inc})})
                        return
                self._json(404, {"error": "Not found"})
            except Exception as exc:
                self._json(400, {"error": str(exc)})

        def do_DELETE(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path.rstrip("/")
            qs = urllib.parse.parse_qs(parsed.query)
            role, identity = self._auth_role(mutating=True)
            if not role:
                self._json(401, {"error": "Unauthorized"})
                return
            proj_match = re.fullmatch(r"/api/projects/([^/]+)", path)
            if proj_match:
                if role == "agent":
                    self._json(403, {"error": "Human control access required"})
                    return
                try:
                    slug = urllib.parse.unquote(proj_match.group(1))
                    res = router.unregister_project(slug)
                    # Preserve both host files and VPS project database on unregister;
                    # permanent VPS data deletion is a separate explicit operation.
                    if res["removed"]:
                        notifier.bump("project.removed", slug)
                    self._json(200 if res["removed"] else 404, res)
                except ValueError as exc:
                    self._json(400, {"error": str(exc)})
                return
            if role != "admin":
                self._json(403, {"error": "Admin access required"})
                return
            if path == "/api/agent-tokens":
                token_id = qs.get("id", [""])[0].strip()
                if not token_id:
                    self._json(400, {"error": "Query parameter 'id' is required"})
                    return
                removed = agent_tokens.remove(token_id)
                self._json(200 if removed else 404, {"ok": removed})
                return
            if path == "/api/devices":
                dev_id = qs.get("id", [""])[0].strip()
                if not dev_id:
                    self._json(400, {"error": "Query parameter 'id' is required"})
                    return
                removed = devices.remove(dev_id)
                if not removed:
                    self._json(404, {"error": "Device not found"})
                    return
                self._json(200, {"ok": True, "removed": dev_id})
                return
            self._json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path.rstrip("/")
            parts = [urllib.parse.unquote(x) for x in path.split("/") if x]

            heartbeat = re.fullmatch(r"/api/instances/([^/]+)/heartbeat", path)
            ack = re.fullmatch(r"/api/deliveries/([0-9]+)/ack", path)
            host_catalog = re.fullmatch(r"/api/hosts/([^/]+)/catalog", path)
            host_app_chats = re.fullmatch(r"/api/hosts/([^/]+)/app-chats", path)
            host_cmd_result = re.fullmatch(r"/api/hosts/([^/]+)/commands/([0-9]+)/result", path)
            if (
                heartbeat
                or ack
                or host_catalog
                or host_app_chats
                or host_cmd_result
                or path in ("/api/instances/register", "/api/hosts/register")
            ):
                try:
                    key = self._instance_key()
                    if heartbeat:
                        iid = urllib.parse.unquote(heartbeat[1])
                        if not router.authenticate(iid, key):
                            raise PermissionError
                        result = router.register(self._read_json(), iid)
                        bump_ev = "instance.updated"
                    elif ack:
                        result = router.ack(int(ack[1]), key, self._read_json())
                        bump_ev = "delivery.updated"
                    elif host_catalog:
                        hid = urllib.parse.unquote(host_catalog[1])
                        if not router.authenticate_host(hid, key):
                            raise PermissionError
                        result = router.sync_host_catalog(hid, self._read_json())
                        bump_ev = "catalog.updated"
                    elif host_app_chats:
                        hid = urllib.parse.unquote(host_app_chats[1])
                        if not router.authenticate_host(hid, key):
                            raise PermissionError
                        result = router.sync_host_app_chats(hid, self._read_json())
                        bump_ev = "app_chats.updated"
                    elif host_cmd_result:
                        hid = urllib.parse.unquote(host_cmd_result[1])
                        if not router.authenticate_host(hid, key):
                            raise PermissionError
                        body = self._read_json(max_bytes=256 * 1024)
                        result = router.complete_host_command(
                            hid,
                            int(host_cmd_result[2]),
                            bool(body.get("ok")),
                            result=body.get("result"),
                            error=str(body.get("error") or ""),
                        )
                        bump_ev = "host_command.updated"
                    elif path == "/api/hosts/register":
                        if not key or not hmac.compare_digest(key, token):
                            raise PermissionError
                        result = router.register_host(self._read_json())
                        bump_ev = "catalog.updated"
                    else:
                        if not key or not hmac.compare_digest(key, token):
                            raise PermissionError
                        result = router.register(self._read_json())
                        bump_ev = "instance.updated"
                    notifier.bump(bump_ev)
                    self._json(200, result)
                except PermissionError:
                    self._json(401, {"error": "Unauthorized"})
                except (KeyError, ValueError, TypeError) as exc:
                    self._json(
                        409 if str(exc) in ("Stale lease", "Delivery revoked") else 400,
                        {"error": str(exc)},
                    )
                return

            # Login & logout (no prior auth required)
            if path == "/api/login":
                try:
                    body = self._read_json(max_bytes=4096)
                except Exception:
                    self._json(400, {"error": "Malformed JSON"})
                    return
                cand = str(body.get("token", "")).strip()
                if not cand or not hmac.compare_digest(cand, token):
                    time.sleep(0.4)
                    self._json(401, {"error": "Invalid access token"})
                    return
                cookie_val = sign_session(token, int(time.time()))
                cookie = build_session_cookie(cookie_val, SESSION_TTL_SEC, self._is_https())
                self._json(200, {"ok": True}, extra_headers=[("Set-Cookie", cookie)])
                return

            if path == "/api/logout":
                cookie = build_session_cookie("", 0, self._is_https())
                self._json(200, {"ok": True}, extra_headers=[("Set-Cookie", cookie)])
                return

            # Device registration (accepts one-time pairCode OR admin auth)
            if path == "/api/devices/register":
                try:
                    body = self._read_json(max_bytes=16 * 1024)
                    role, _ = self._auth_role(mutating=True)
                    if role != "admin":
                        if pairing.locked():
                            self._json(429, {"error": "Too many wrong pairing codes; try again in 10 minutes"})
                            return
                        code = str(body.get("pairCode", ""))
                        if not code or not pairing.consume(code):
                            self._json(401, {"error": "Invalid or expired pairing code"})
                            return
                    dev, key = devices.register(
                        device_id=str(body.get("id", "")),
                        name=str(body.get("name", "")),
                        platform_name=str(body.get("platform", "android")),
                        version=str(body.get("version", "")),
                    )
                    self._json(200, {
                        "ok": True,
                        "device": dev,
                        "deviceKey": key,
                        "serverUrl": self._base_server_url(),
                    })
                except Exception as exc:
                    self._json(400, {"error": str(exc)})
                return

            role, identity = self._auth_role(mutating=True)
            if not role:
                self._json(401, {"error": "Unauthorized"})
                return

            try:
                body = self._read_json()
                host_action = re.fullmatch(r"/api/hosts/([^/]+)/app-chats/action", path)
                if host_action:
                    if role == "agent":
                        self._json(403, {"error": "Human control access required"})
                        return
                    hid = urllib.parse.unquote(host_action[1])
                    app = str(body.get("app") or "").strip()
                    action = str(body.get("action") or "").strip()
                    wait_flag = body.get("wait", True) is not False
                    default_wait = 45.0 if action in ("start", "send") else 30.0
                    try:
                        wait_sec = max(1.0, min(55.0, float(body.get("timeout", default_wait))))
                    except (TypeError, ValueError):
                        wait_sec = default_wait
                    enq = router.enqueue_host_command(hid, app, action, body, ttl=max(60, int(wait_sec) + 30))
                    notifier.bump("host.command", hid)
                    if not wait_flag:
                        self._json(202, enq)
                        return
                    deadline = time.monotonic() + wait_sec
                    ver = notifier._version
                    cmd_state = router.get_host_command(enq["id"])
                    while cmd_state and cmd_state["state"] in ("queued", "running") and time.monotonic() < deadline:
                        rem = max(0.1, min(1.5, deadline - time.monotonic()))
                        ver, _ = notifier.wait_after(ver, timeout=rem)
                        cmd_state = router.get_host_command(enq["id"])
                    code = 200 if (cmd_state and cmd_state["state"] == "done") else (202 if (cmd_state and cmd_state["state"] in ("queued", "running")) else 502)
                    self._json(code, cmd_state or enq)
                    return
                if path == "/api/agent-tokens":
                    if role != "admin":
                        self._json(403, {"error": "Admin access required"})
                        return
                    record, raw = agent_tokens.register_agent(str(body.get("agent", "")), str(body.get("name", "")))
                    self._json(201, {"token": record, "agentToken": raw})
                    return
                if role == "agent":
                    # Agents use project tools; administration and human controls stay separate.
                    direct = len(parts) == 4 and parts[:2] == ["api", "projects"] and parts[3] in {"messages", "unlock"}
                    heartbeat_route = len(parts) == 5 and parts[:2] == ["api", "projects"] and parts[3:] == ["sessions", "heartbeat"]
                    tool_route = len(parts) == 5 and parts[:2] == ["api", "projects"] and parts[3] == "tool"
                    if not (direct or heartbeat_route or tool_route):
                        raise PermissionError("Agent tokens cannot perform this action")
                    args = body.get("args", {}) if tool_route else body
                    if not isinstance(args, dict):
                        raise ValueError("args must be an object")
                    for values in (body, args):
                        for field in ("agent", "sender", "from"):
                            if field in values and str(values[field]).strip().lower() != identity:
                                raise PermissionError("Token is bound to " + identity)
                        if values.get("aliases") or values.get("force"):
                            raise PermissionError("Agent tokens cannot use aliases or force locks")
                    body["agent"] = identity
                    body["aliases"] = []
                if path == "/api/pairing-code":
                    if role != "admin":
                        self._json(403, {"error": "Admin access required"})
                        return
                    code, exp = pairing.create()
                    srv_url = self._base_server_url()
                    pair_url = f"agentbus://pair?server={urllib.parse.quote(srv_url, safe='')}&code={code}"
                    qr_svg = try_generate_qr_svg(pair_url)
                    self._json(200, {
                        "code": code,
                        "formattedCode": f"{code[:4]}-{code[4:]}",
                        "expiresAt": int(exp * 1000),
                        "servers": [srv_url],
                        "pairUrl": pair_url,
                        "qrSvg": qr_svg,
                    })
                    return

                if path == "/api/projects/register":
                    if role == "agent":
                        raise PermissionError("Human control access required")
                    res = router.register_project(body)
                    with scoped_context(bus_dir=safe_project_dir(res["slug"])):
                        init_db()
                    notifier.bump("project.registered", res["slug"])
                    self._json(201, res)
                    return

                if len(parts) == 4 and parts[0] == "api" and parts[1] == "projects":
                    slug, action = parts[2], parts[3]
                    if action == "threads":
                        if role == "agent":
                            raise PermissionError("Human control access required")
                        with scoped_context(bus_dir=safe_project_dir(slug)):
                            init_db()
                        try:
                            res = router.create_thread(slug, body)
                        except ValueError as exc:
                            if str(exc) == "Thread already exists":
                                self._json(409, {"error": str(exc)})
                                return
                            raise
                        notifier.bump("policy.updated", slug)
                        self._json(201, res)
                        return
                    caller = str(body.get("agent", "deepak")).strip().lower() or "deepak"
                    aliases = set(body["aliases"]) if isinstance(body.get("aliases"), list) else set()
                    with scoped_context(bus_dir=safe_project_dir(slug), agent=caller, aliases=aliases):
                        init_db()
                        if action == "messages":
                            if role == "agent":
                                tid = str(body.get("thread_id") or "general").strip() or "general"
                                ok_post, deny_reason = router.can_agent_post(slug, tid, caller)
                                if not ok_post:
                                    raise PermissionError(deny_reason)
                            res = tool_post_message(body)
                            agents_dir.touch(caller, "post_message", slug)
                            if caller == "deepak":
                                router.ensure_room_seeded(
                                    slug,
                                    res["thread_id"],
                                    title=str(body.get("thread_title") or ""),
                                )
                            sync_after_post(slug)
                            notifier.bump("message.posted", slug)
                            self._json(200, res)
                            return
                        if action == "unlock":
                            res = tool_release_lock(body)
                            notifier.bump("lock.released", slug)
                            self._json(200, res)
                            return

                if len(parts) == 5 and parts[0] == "api" and parts[1] == "projects" and parts[3] == "sessions" and parts[4] == "heartbeat":
                    slug = parts[2]
                    caller = str(body.get("agent", "unknown")).strip().lower() or "unknown"
                    with scoped_context(bus_dir=safe_project_dir(slug), agent=caller):
                        init_db()
                        res = tool_heartbeat_session(body)
                    agents_dir.touch(caller, "heartbeat_session", slug)
                    notifier.bump("session.updated", slug)
                    self._json(200, res)
                    return

                if len(parts) == 6 and parts[0] == "api" and parts[1] == "projects" and parts[3] == "sessions" and parts[5] == "control":
                    slug, sid = parts[2], parts[4]
                    actor = str(body.get("agent", "deepak")).strip().lower() or "deepak"
                    with scoped_context(bus_dir=safe_project_dir(slug), agent=actor):
                        init_db()
                        res = control_session(
                            sid,
                            str(body.get("action", "")),
                            note=str(body.get("note", "")),
                            actor=actor,
                            thread_id=str(body.get("thread_id", "")),
                        )
                    notifier.bump("session.controlled", slug)
                    self._json(200, res)
                    return

                if len(parts) == 5 and parts[0] == "api" and parts[1] == "projects" and parts[3] == "tool":
                    slug, tool_name = parts[2], parts[4]
                    fn = TOOL_DISPATCH.get(tool_name)
                    if fn is None:
                        self._json(404, {"error": f"Unknown tool: {tool_name}"})
                        return
                    caller = str(body.get("agent", "unknown")).strip().lower() or "unknown"
                    aliases = set(body.get("aliases") or [])
                    with scoped_context(bus_dir=safe_project_dir(slug), agent=caller, aliases=aliases):
                        init_db()
                        if tool_name == "post_message" and role == "agent":
                            t_args = body.get("args") or {}
                            tid = str(t_args.get("thread_id") or "general").strip() or "general"
                            ok_post, deny_reason = router.can_agent_post(slug, tid, caller)
                            if not ok_post:
                                raise PermissionError(deny_reason)
                        res = fn(body.get("args") or {})
                    if tool_name == "post_message":
                        sync_after_post(slug)
                    agents_dir.touch(caller, tool_name, slug)
                    if tool_name in ("post_message", "claim_lock", "release_lock", "set_status", "heartbeat_session"):
                        notifier.bump(tool_name, slug)
                    self._json(200, res)
                    return

                self._json(404, {"error": "Not found"})
            except PermissionError as exc:
                self._json(403, {"error": str(exc)})
            except LookupError as exc:
                self._json(404, {"error": str(exc)})
            except Exception as exc:
                self._json(400, {"error": str(exc)})

    httpd = http.server.ThreadingHTTPServer((ns.host, ns.port), Handler)
    sys.stderr.write(f"[agent-bus] Control Hub & API v{HUB_VERSION} listening on http://{ns.host}:{ns.port}\n")
    sys.stderr.write(f"[agent-bus] Auth token file: {auth_path}\n")
    if public_url:
        sys.stderr.write(f"[agent-bus] Public URL: {public_url}\n")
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
    if REMOTE_URL and os.environ.get("AGENT_BUS_BRIDGE_CONFIG"):
        from agent_bus_bridge import start_mcp
        start_mcp(sys.modules[__name__])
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
