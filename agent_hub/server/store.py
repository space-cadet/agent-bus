"""Unified SQLite WAL store, forward-only migrations, backups, and Markdown export."""

from __future__ import annotations

import datetime
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
OWNER_AGENT_ID = "deepak"
SYSTEM_AGENT_ID = "system"
OWNER_PRINCIPAL_ID = "owner:deepak"
UTC = datetime.timezone.utc

# SQLite 3.51.0 (macOS/Clang) has a C-level mutex lock-order inversion between
# concurrent sqlite3_open_v2 (connect) and sqlite3_close_v2 (close) on WAL files.
# Serializing only open/close avoids the deadlock without serializing SQL queries.
# Lock ordering is strictly: HubStore._write_lock -> _CONN_LIFECYCLE_LOCK.
_CONN_LIFECYCLE_LOCK = threading.Lock()


class HubStore:
    """Thread-safe SQLite WAL database wrapper for Agent Hub v3."""

    def __init__(self, db_path: Path, *, auto_migrate: bool = True) -> None:
        self.db_path = Path(db_path).expanduser().resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()
        self._init_wal()
        if auto_migrate:
            self.migrate()
            self.seed_builtin_actors()

    def _connect(self) -> sqlite3.Connection:
        with _CONN_LIFECYCLE_LOCK:
            conn = sqlite3.connect(
                str(self.db_path),
                timeout=10.0,
                isolation_level=None,
                check_same_thread=False,
            )
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 10000")
            return conn
        except Exception:
            self._close(conn)
            raise

    @staticmethod
    def _close(conn: sqlite3.Connection) -> None:
        with _CONN_LIFECYCLE_LOCK:
            conn.close()

    def _init_wal(self) -> None:
        with self._write_lock:
            conn = self._connect()
            try:
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("PRAGMA synchronous = NORMAL")
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS schema_migrations (
                        version TEXT PRIMARY KEY,
                        applied_at REAL NOT NULL
                    )"""
                )
            finally:
                self._close(conn)

    @contextmanager
    def read_conn(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            self._close(conn)

    @contextmanager
    def write_tx(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                self._close(conn)

    def migrate(self, migrations_dir: Path | None = None) -> list[str]:
        mdir = migrations_dir or MIGRATIONS_DIR
        files = sorted(p for p in mdir.glob("*.sql") if p.is_file())
        applied: list[str] = []
        with self._write_lock:
            conn = self._connect()
            try:
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS schema_migrations (
                        version TEXT PRIMARY KEY,
                        applied_at REAL NOT NULL
                    )"""
                )
                done = {
                    str(r["version"])
                    for r in conn.execute("SELECT version FROM schema_migrations")
                }
                for path in files:
                    version = path.stem
                    if version in done:
                        continue
                    sql = path.read_text(encoding="utf-8")
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        # executescript issues implicit COMMIT; execute statements individually
                        # to preserve transaction atomicity.
                        self._exec_sql_statements(conn, sql)
                        conn.execute(
                            "INSERT INTO schema_migrations(version, applied_at) VALUES(?, ?)",
                            (version, time.time()),
                        )
                        conn.execute("COMMIT")
                        applied.append(version)
                    except Exception:
                        if conn.in_transaction:
                            conn.execute("ROLLBACK")
                        raise
            finally:
                self._close(conn)
        return applied

    @staticmethod
    def _exec_sql_statements(conn: sqlite3.Connection, sql: str) -> None:
        buf: list[str] = []
        in_trigger = False
        for line in sql.splitlines():
            stripped = line.strip()
            if not buf and (not stripped or stripped.startswith("--")):
                continue
            buf.append(line)
            upper = stripped.upper()
            if "CREATE TRIGGER" in upper:
                in_trigger = True
            if in_trigger:
                if upper == "END;" or upper.endswith(" END;"):
                    stmt = "\n".join(buf).strip()
                    if stmt:
                        conn.execute(stmt)
                    buf = []
                    in_trigger = False
            elif stripped.endswith(";"):
                chunk = "\n".join(buf)
                if sqlite3.complete_statement(chunk):
                    stmt = chunk.strip()
                    if stmt:
                        conn.execute(stmt)
                    buf = []
        remainder = "\n".join(buf).strip()
        if remainder:
            conn.execute(remainder)

    def applied_migrations(self) -> list[str]:
        with self.read_conn() as conn:
            rows = conn.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            ).fetchall()
            return [str(r["version"]) for r in rows]

    def seed_builtin_actors(self) -> None:
        now = time.time()
        with self.write_tx() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO agents
                   (agent_id, kind, display_name, description, capabilities_json, is_cloud, active, created_at, updated_at)
                   VALUES (?, 'human', 'Deepak', 'Workspace owner', '{}', 0, 1, ?, ?)""",
                (OWNER_AGENT_ID, now, now),
            )
            conn.execute(
                """INSERT OR IGNORE INTO agents
                   (agent_id, kind, display_name, description, capabilities_json, is_cloud, active, created_at, updated_at)
                   VALUES (?, 'system', 'Agent Hub', 'System notifications', '{}', 0, 0, ?, ?)""",
                (SYSTEM_AGENT_ID, now, now),
            )
            conn.execute(
                """INSERT OR IGNORE INTO principals
                   (principal_id, role, display_name, agent_id, host_id, meta_json, disabled, created_at, last_seen_at)
                   VALUES (?, 'admin', 'Deepak', ?, NULL, '{}', 0, ?, NULL)""",
                (OWNER_PRINCIPAL_ID, OWNER_AGENT_ID, now),
            )

    def backup(self, dest_path: Path) -> Path:
        dest = Path(dest_path).expanduser().resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.parent / f".{dest.name}.tmp.{os.getpid()}.{time.time_ns()}"
        escaped = str(tmp).replace("'", "''")
        try:
            with self._write_lock:
                conn = self._connect()
                try:
                    conn.execute(f"VACUUM INTO '{escaped}'")
                finally:
                    self._close(conn)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, dest)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return dest

    def export_chat_markdown(self, chat_id: str) -> str:
        with self.read_conn() as conn:
            chat = conn.execute(
                "SELECT * FROM chats WHERE chat_id = ?", (chat_id,)
            ).fetchone()
            if not chat:
                raise LookupError(f"Chat not found: {chat_id}")
            msgs = conn.execute(
                "SELECT * FROM messages WHERE chat_id = ? ORDER BY seq ASC",
                (chat_id,),
            ).fetchall()
        title = chat["title"] or chat["slug"] or chat["chat_id"]
        lines = [
            f"# {title}",
            "",
            f"- **Chat ID:** `{chat['chat_id']}`",
            f"- **Project:** `{chat['project_id'] or 'standalone'}`",
            f"- **Status:** `{chat['status']}`",
            f"- **Membership:** `{chat['membership_mode']}`",
            f"- **Autonomy:** `{chat['autonomy']}`",
            "",
        ]
        if not msgs:
            lines.append("_No messages yet._")
            return "\n".join(lines) + "\n"
        for msg in msgs:
            ts = datetime.datetime.fromtimestamp(float(msg["created_at"]), tz=UTC).isoformat()
            recips = json.loads(msg["recipients_json"] or "[]")
            recip_str = ", ".join(recips) if recips else "all"
            header = f"## #{msg['seq']} · `{msg['kind']}` · `{msg['sender_id']}` → `{recip_str}`"
            if msg["subject"]:
                header += f" — {msg['subject']}"
            lines.extend([header, f"*{ts} · `{msg['message_id']}`*", "", msg["body"].rstrip(), ""])
            refs = json.loads(msg["refs_json"] or "[]")
            if refs:
                lines.append("Refs: " + ", ".join(f"`{r}`" for r in refs))
                lines.append("")
            lines.append("---")
            lines.append("")
        return "\n".join(lines)
