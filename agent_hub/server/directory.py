"""Canonical agent directory, alias management, and room-scoped validation hints."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from typing import Any

from agent_hub.server.errors import ApiError
from agent_hub.server.store import OWNER_AGENT_ID, SYSTEM_AGENT_ID, HubStore

AGENT_ID_RE = re.compile(r"^[a-z][a-z0-9._-]{0,79}$")
RESERVED_AGENT_IDS = {"all", "unknown", "none", "null", "admin", "session"}


def normalize_agent_id(raw: str) -> str:
    clean = str(raw or "").strip().lower()
    if not AGENT_ID_RE.match(clean) or clean in RESERVED_AGENT_IDS:
        raise ApiError(400, "invalid_agent_id", f"Invalid canonical agent id: {raw!r}")
    return clean


def normalize_alias(raw: str) -> str:
    clean = str(raw or "").strip().lower()
    if not AGENT_ID_RE.match(clean) or clean in RESERVED_AGENT_IDS:
        raise ApiError(400, "invalid_alias", f"Invalid alias: {raw!r}")
    return clean


class DirectoryService:
    def __init__(self, store: HubStore, *, worker_online_ttl_sec: int = 90) -> None:
        self.store = store
        self.worker_online_ttl_sec = worker_online_ttl_sec

    @staticmethod
    def _online_map(conn: sqlite3.Connection, worker_online_ttl_sec: int, now: float) -> dict[str, bool]:
        online: dict[str, bool] = {}
        cutoff = now - worker_online_ttl_sec
        for r in conn.execute(
            "SELECT agent_id, state, last_heartbeat_at FROM workers"
        ).fetchall():
            aid = str(r["agent_id"])
            is_up = float(r["last_heartbeat_at"] or 0.0) >= cutoff and r["state"] != "offline"
            if is_up:
                online[aid] = True
            else:
                online.setdefault(aid, False)
        for r in conn.execute(
            "SELECT agent_id, kind, active FROM agents WHERE kind = 'human' AND active = 1"
        ).fetchall():
            online[str(r["agent_id"])] = True
        return online

    def list_agents(
        self,
        conn: sqlite3.Connection | None = None,
        *,
        include_inactive: bool = False,
        include_system: bool = False,
        include_aliases: bool = True,
    ) -> list[dict[str, Any]]:
        if conn is None:
            with self.store.read_conn() as c:
                return self.list_agents(
                    c,
                    include_inactive=include_inactive,
                    include_system=include_system,
                    include_aliases=include_aliases,
                )
        now = time.time()
        online_map = self._online_map(conn, self.worker_online_ttl_sec, now)
        alias_map: dict[str, list[str]] = {}
        if include_aliases:
            for ar in conn.execute(
                "SELECT alias, agent_id FROM agent_aliases ORDER BY alias ASC"
            ).fetchall():
                alias_map.setdefault(str(ar["agent_id"]), []).append(str(ar["alias"]))
        clauses = []
        if not include_inactive:
            clauses.append("active = 1")
        if not include_system:
            clauses.append("kind != 'system'")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(f"SELECT * FROM agents {where} ORDER BY kind DESC, agent_id ASC").fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            aid = str(r["agent_id"])
            item: dict[str, Any] = {
                "id": aid,
                "kind": str(r["kind"]),
                "display_name": str(r["display_name"]),
                "description": str(r["description"] or ""),
                "capabilities": json.loads(r["capabilities_json"] or "{}"),
                "is_cloud": bool(r["is_cloud"]),
                "active": bool(r["active"]),
                "online": bool(online_map.get(aid, False)),
            }
            if include_aliases:
                item["aliases"] = alias_map.get(aid, [])
            out.append(item)
        return out

    def upsert_agent(
        self,
        *,
        agent_id: str,
        display_name: str,
        kind: str = "agent",
        description: str = "",
        capabilities: dict[str, Any] | None = None,
        is_cloud: bool = False,
        active: bool = True,
    ) -> dict[str, Any]:
        aid = normalize_agent_id(agent_id)
        if aid == SYSTEM_AGENT_ID:
            raise ApiError(400, "invalid_agent_id", "Cannot modify system actor")
        if kind not in ("human", "agent"):
            raise ApiError(400, "invalid_kind", "Agent kind must be 'human' or 'agent'")
        now = time.time()
        with self.store.write_tx() as conn:
            alias_collision = conn.execute(
                "SELECT agent_id FROM agent_aliases WHERE alias = ?", (aid,)
            ).fetchone()
            if alias_collision:
                raise ApiError(
                    409,
                    "alias_collision",
                    f"'{aid}' is already registered as an alias for '{alias_collision['agent_id']}'",
                )
            conn.execute(
                """INSERT INTO agents
                   (agent_id, kind, display_name, description, capabilities_json, is_cloud, active, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(agent_id) DO UPDATE SET
                     display_name = excluded.display_name,
                     description = excluded.description,
                     capabilities_json = excluded.capabilities_json,
                     is_cloud = excluded.is_cloud,
                     active = excluded.active,
                     updated_at = excluded.updated_at""",
                (
                    aid,
                    kind,
                    display_name.strip()[:80] or aid,
                    description.strip()[:240],
                    json.dumps(capabilities or {}),
                    1 if is_cloud else 0,
                    1 if active else 0,
                    now,
                    now,
                ),
            )
            return self._get_agent_row(conn, aid)

    def update_agent(self, agent_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        aid = normalize_agent_id(agent_id)
        if aid == SYSTEM_AGENT_ID:
            raise ApiError(400, "invalid_agent_id", "Cannot modify system actor")
        now = time.time()
        with self.store.write_tx() as conn:
            row = conn.execute("SELECT * FROM agents WHERE agent_id = ?", (aid,)).fetchone()
            if not row:
                raise ApiError(404, "agent_not_found", f"Agent not found: {aid}")
            disp = str(patch["display_name"]).strip()[:80] if "display_name" in patch and patch["display_name"] is not None else row["display_name"]
            desc = str(patch["description"]).strip()[:240] if "description" in patch and patch["description"] is not None else row["description"]
            caps = json.dumps(patch["capabilities"]) if "capabilities" in patch and patch["capabilities"] is not None else row["capabilities_json"]
            is_cloud = (1 if patch["is_cloud"] else 0) if "is_cloud" in patch and patch["is_cloud"] is not None else row["is_cloud"]
            active = (1 if patch["active"] else 0) if "active" in patch and patch["active"] is not None else row["active"]
            conn.execute(
                """UPDATE agents
                   SET display_name = ?, description = ?, capabilities_json = ?,
                       is_cloud = ?, active = ?, updated_at = ?
                   WHERE agent_id = ?""",
                (disp or aid, desc, caps, is_cloud, active, now, aid),
            )
            return self._get_agent_row(conn, aid)

    def _get_agent_row(self, conn: sqlite3.Connection, agent_id: str) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
        if not row:
            raise ApiError(404, "agent_not_found", f"Agent not found: {agent_id}")
        aliases = [
            str(r["alias"])
            for r in conn.execute(
                "SELECT alias FROM agent_aliases WHERE agent_id = ? ORDER BY alias ASC",
                (agent_id,),
            ).fetchall()
        ]
        online_map = self._online_map(conn, self.worker_online_ttl_sec, time.time())
        return {
            "id": str(row["agent_id"]),
            "kind": str(row["kind"]),
            "display_name": str(row["display_name"]),
            "description": str(row["description"] or ""),
            "capabilities": json.loads(row["capabilities_json"] or "{}"),
            "is_cloud": bool(row["is_cloud"]),
            "active": bool(row["active"]),
            "online": bool(online_map.get(str(row["agent_id"]), False)),
            "aliases": aliases,
        }

    def add_alias(self, alias: str, agent_id: str) -> dict[str, Any]:
        clean_alias = normalize_alias(alias)
        aid = normalize_agent_id(agent_id)
        now = time.time()
        with self.store.write_tx() as conn:
            if not conn.execute("SELECT 1 FROM agents WHERE agent_id = ? AND kind != 'system'", (aid,)).fetchone():
                raise ApiError(404, "agent_not_found", f"Unknown agent: {aid}")
            if conn.execute("SELECT 1 FROM agents WHERE agent_id = ?", (clean_alias,)).fetchone():
                raise ApiError(409, "alias_collision", f"'{clean_alias}' matches an existing canonical agent id")
            existing = conn.execute(
                "SELECT agent_id FROM agent_aliases WHERE alias = ?", (clean_alias,)
            ).fetchone()
            if existing and str(existing["agent_id"]) != aid:
                raise ApiError(
                    409,
                    "alias_exists",
                    f"Alias '{clean_alias}' already maps to '{existing['agent_id']}'",
                )
            conn.execute(
                "INSERT OR IGNORE INTO agent_aliases(alias, agent_id, created_at) VALUES(?, ?, ?)",
                (clean_alias, aid, now),
            )
        return {"alias": clean_alias, "agent_id": aid}

    def remove_alias(self, alias: str) -> dict[str, Any]:
        clean_alias = alias.strip().lower()
        with self.store.write_tx() as conn:
            cur = conn.execute("DELETE FROM agent_aliases WHERE alias = ?", (clean_alias,))
            if cur.rowcount == 0:
                raise ApiError(404, "alias_not_found", f"Alias not found: {clean_alias}")
        return {"ok": True, "alias": clean_alias}

    def resolve_alias(self, conn: sqlite3.Connection, raw: str) -> str | None:
        row = conn.execute(
            "SELECT agent_id FROM agent_aliases WHERE alias = ?",
            (raw.strip().lower(),),
        ).fetchone()
        return str(row["agent_id"]) if row else None

    def human_agent_ids(self, conn: sqlite3.Connection) -> set[str]:
        rows = conn.execute(
            "SELECT agent_id FROM agents WHERE kind = 'human' AND active = 1"
        ).fetchall()
        ids = {str(r["agent_id"]) for r in rows}
        ids.add(OWNER_AGENT_ID)
        return ids

    def build_invalid_recipients_error(
        self,
        conn: sqlite3.Connection,
        invalid_targets: list[str],
        room_members: set[str],
    ) -> dict[str, Any]:
        """Return strictly room-scoped sanitized hints (never leaks non-room agents)."""
        now = time.time()
        online_map = self._online_map(conn, self.worker_online_ttl_sec, now)
        allowed_ids = set(room_members) | self.human_agent_ids(conn)
        allowed_recipients: list[dict[str, Any]] = []
        if allowed_ids:
            marks = ",".join("?" for _ in allowed_ids)
            rows = conn.execute(
                f"SELECT agent_id, display_name FROM agents WHERE agent_id IN ({marks}) AND active = 1 ORDER BY agent_id ASC",
                list(allowed_ids),
            ).fetchall()
            for r in rows:
                aid = str(r["agent_id"])
                allowed_recipients.append(
                    {
                        "id": aid,
                        "display_name": str(r["display_name"]),
                        "online": bool(online_map.get(aid, False)),
                    }
                )
        allowed_id_set = {item["id"] for item in allowed_recipients}
        suggestions: dict[str, str] = {}
        for target in invalid_targets:
            mapped = self.resolve_alias(conn, target)
            if mapped and mapped in allowed_id_set:
                suggestions[target] = mapped
        return {
            "invalid_recipients": invalid_targets,
            "allowed_recipients": allowed_recipients,
            "suggestions": suggestions,
            "hint": "Use canonical agent IDs from allowed_recipients, or call list_agents() to inspect the directory.",
        }
