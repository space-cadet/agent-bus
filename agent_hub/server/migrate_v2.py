"""Idempotent lossless migration from Agent Bus v2 (~/.agent-bus/) to Agent Hub v3 (hub.sqlite)."""

from __future__ import annotations

import datetime
import json
import re
import shutil
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from agent_hub.server.auth import sha256_hex
from agent_hub.server.config import ServerConfig, load_or_create_server_bootstrap
from agent_hub.server.projects import WORKSPACE_MODES, min_workspace_mode
from agent_hub.server.store import OWNER_AGENT_ID, OWNER_PRINCIPAL_ID, SYSTEM_AGENT_ID, HubStore
from agent_hub.ulid import ulid_from_timestamp_and_seed

DEFAULT_LEGACY_ALIAS_MAP = {
    "antigravity": "neon",
    "gemini": "neon",
    "emmy": "dot",
    "admin": OWNER_AGENT_ID,
    "owner": OWNER_AGENT_ID,
}
DEFAULT_SEED_ALIASES = {
    "gemini": "neon",
    "antigravity": "neon",
    "emmy": "dot",
}
REPLY_REF_RE = re.compile(r"^a2a:reply:(\d+)$")
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def _parse_ts(raw: Any, fallback: float) -> float:
    if isinstance(raw, (int, float)) and raw > 0:
        return float(raw)
    if not raw or not isinstance(raw, str):
        return fallback
    text = raw.strip()
    if text.endswith(" IST"):
        text = text[:-4].strip() + "+05:30"
    for candidate in (text, text.replace(" ", "T")):
        try:
            dt = datetime.datetime.fromisoformat(candidate)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=IST)
            return dt.timestamp()
        except ValueError:
            continue
    return fallback


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone()
    return row is not None


def _normalize_actor(
    raw: str,
    *,
    known_agents: set[str],
    alias_map: dict[str, str],
) -> tuple[str, str | None]:
    clean = str(raw or "").strip().lower()
    if not clean:
        return SYSTEM_AGENT_ID, None
    mapped = alias_map.get(clean, clean)
    if mapped != clean:
        return mapped, clean
    if mapped in known_agents or mapped in (OWNER_AGENT_ID, SYSTEM_AGENT_ID):
        return mapped, None
    return mapped, None


def _ensure_agent_row(
    conn: sqlite3.Connection,
    agent_id: str,
    now: float,
    *,
    kind: str = "agent",
    is_cloud: bool = False,
) -> None:
    if agent_id in (OWNER_AGENT_ID, SYSTEM_AGENT_ID, "unknown"):
        return
    disp = agent_id.replace("-", " ").replace("_", " ").title()
    conn.execute(
        """INSERT INTO agents
           (agent_id, kind, display_name, description, capabilities_json, is_cloud, active, created_at, updated_at)
           VALUES (?, ?, ?, '', '{}', ?, 1, ?, ?)
           ON CONFLICT(agent_id) DO UPDATE SET
             is_cloud = CASE WHEN excluded.is_cloud = 1 THEN 1 ELSE agents.is_cloud END,
             updated_at = excluded.updated_at""",
        (agent_id, kind, disp, 1 if is_cloud else 0, now, now),
    )


def _open_ro_sqlite(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def _normalize_v2_app_chats(raw_json: str, fallback_updated: float) -> str:
    try:
        data = json.loads(raw_json or "{}")
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    apps: dict[str, list[dict[str, Any]]] = {}
    seen: set[tuple[str, str]] = set()
    raw_apps = data.get("apps")
    if isinstance(raw_apps, dict):
        for app_name, items in raw_apps.items():
            if not isinstance(items, list):
                continue
            bucket = apps.setdefault(str(app_name), [])
            for item in items:
                if not isinstance(item, dict):
                    continue
                key = (str(item.get("app") or app_name), str(item.get("id") or ""))
                if key[1] and key not in seen:
                    seen.add(key)
                    bucket.append(item)
    raw_chats = data.get("chats")
    if isinstance(raw_chats, list):
        for item in raw_chats:
            if not isinstance(item, dict):
                continue
            app_name = str(item.get("app") or "").strip()
            cid = str(item.get("id") or "").strip()
            if not app_name or not cid or (app_name, cid) in seen:
                continue
            seen.add((app_name, cid))
            apps.setdefault(app_name, []).append(item)
    status = data.get("status") if isinstance(data.get("status"), dict) else {}
    upd = data.get("updated_at")
    updated_at = float(upd) if isinstance(upd, (int, float)) and upd > 0 else fallback_updated
    return json.dumps({"apps": apps, "status": status, "updated_at": updated_at})


def _normalize_v2_worker_telemetry(info: dict[str, Any], state: str) -> dict[str, Any]:
    raw_tel = info.get("telemetry")
    tel = dict(raw_tel) if isinstance(raw_tel, dict) else {}
    raw_lt = info.get("last_turn")
    if isinstance(raw_lt, dict) and "last_turn" not in tel:
        lt: dict[str, Any] = {}
        for src_k, dst_k in (
            ("project", "project_id"),
            ("project_id", "project_id"),
            ("thread_id", "chat_id"),
            ("chat_id", "chat_id"),
            ("job_id", "job_id"),
            ("message_id", "message_id"),
            ("model", "model"),
            ("effort", "effort"),
            ("duration_sec", "duration_sec"),
            ("status", "status"),
            ("error", "error"),
            ("usage", "usage"),
            ("finished_at", "finished_at"),
        ):
            if raw_lt.get(src_k) is not None and dst_k not in lt:
                lt[dst_k] = raw_lt[src_k]
        if lt:
            tel["last_turn"] = lt
    raw_act = info.get("activity")
    if state == "busy" and isinstance(raw_act, dict) and "activity" not in tel:
        act: dict[str, Any] = {}
        for src_k, dst_k in (
            ("project", "project_id"),
            ("project_id", "project_id"),
            ("thread_id", "chat_id"),
            ("chat_id", "chat_id"),
            ("job_id", "job_id"),
            ("message_id", "message_id"),
            ("sender", "sender_id"),
            ("sender_id", "sender_id"),
            ("workspace_access", "workspace_access"),
            ("model", "model"),
            ("effort", "effort"),
            ("started_at", "started_at"),
            ("phase", "phase"),
        ):
            if raw_act.get(src_k) is not None and dst_k not in act:
                act[dst_k] = raw_act[src_k]
        if act:
            tel["activity"] = act
    return tel


def migrate_v2(
    source_dir: Path,
    target_dir: Path,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Read v2 state read-only from `source_dir` and import idempotently into `target_dir/hub.sqlite`."""
    src = Path(source_dir).expanduser().resolve()
    dst = Path(target_dir).expanduser().resolve()
    if not src.exists():
        raise FileNotFoundError(f"Source v2 directory not found: {src}")

    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    work_dir = dst
    if dry_run:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="agent-hub-migrate-dryrun-")
        work_dir = Path(tmp_ctx.name)
        existing_db = dst / "hub.sqlite"
        if existing_db.is_file():
            shutil.copy2(existing_db, work_dir / "hub.sqlite")
        existing_srv = dst / "server.json"
        if existing_srv.is_file():
            shutil.copy2(existing_srv, work_dir / "server.json")

    summary: dict[str, Any] = {
        "dry_run": dry_run,
        "source_dir": str(src),
        "target_dir": str(dst),
        "admin_credentials": 0,
        "devices": 0,
        "agent_tokens": 0,
        "agents": 0,
        "aliases": 0,
        "hosts": 0,
        "host_workspaces": 0,
        "projects": 0,
        "workers": 0,
        "chats": 0,
        "messages": 0,
        "read_cursors": 0,
        "locks": 0,
        "queued_jobs": 0,
        "host_app_chats": 0,
    }

    try:
        cfg = ServerConfig.from_env(base_dir=work_dir)
        auth_json = _read_json(src / "auth.json", {})
        admin_raw = str(auth_json.get("token", "")).strip() if isinstance(auth_json, dict) else ""
        if not dry_run or not (work_dir / "server.json").exists():
            load_or_create_server_bootstrap(cfg, session_secret=admin_raw or None)

        store = HubStore(cfg.db_path)
        now = time.time()
        known_agents: set[str] = {OWNER_AGENT_ID, SYSTEM_AGENT_ID}
        policies: dict[tuple[str, str], dict[str, Any]] = {}

        with store.write_tx() as conn:
            # 1. Admin credential from auth.json (exact SHA-256 hash)
            if admin_raw:
                digest = sha256_hex(admin_raw)
                cid = ulid_from_timestamp_and_seed(int(now * 1000), f"v2:admin:{digest}")
                cur = conn.execute(
                    """INSERT OR IGNORE INTO credentials
                       (credential_id, principal_id, token_hash, label, scopes_json, created_at)
                       VALUES (?, ?, ?, 'migrated-admin', '["*"]', ?)""",
                    (cid, OWNER_PRINCIPAL_ID, digest, _parse_ts(auth_json.get("created_at"), now)),
                )
                summary["admin_credentials"] += cur.rowcount

            # 2. Paired devices from devices.json (exact key_hash — zero re-pairing!)
            devices_raw = _read_json(src / "devices.json", [])
            if isinstance(devices_raw, list):
                for dev in devices_raw:
                    if not isinstance(dev, dict):
                        continue
                    dev_id = str(dev.get("id", "")).strip()
                    key_hash = str(dev.get("key_hash", "")).strip().lower()
                    if not dev_id or not key_hash:
                        continue
                    pid = f"device:{dev_id}"
                    created = _parse_ts(dev.get("created_at"), now)
                    last_seen = _parse_ts(dev.get("last_seen_at"), created)
                    meta = {
                        "device_id": dev_id,
                        "platform": str(dev.get("platform", "unknown"))[:40],
                        "version": str(dev.get("version", ""))[:80],
                    }
                    conn.execute(
                        """INSERT INTO principals
                           (principal_id, role, display_name, agent_id, host_id, meta_json, disabled, created_at, last_seen_at)
                           VALUES (?, 'device', ?, NULL, NULL, ?, 0, ?, ?)
                           ON CONFLICT(principal_id) DO UPDATE SET
                             display_name = excluded.display_name,
                             meta_json = excluded.meta_json,
                             last_seen_at = COALESCE(excluded.last_seen_at, principals.last_seen_at)""",
                        (pid, str(dev.get("name") or dev_id)[:80], json.dumps(meta), created, last_seen),
                    )
                    cred_id = ulid_from_timestamp_and_seed(int(created * 1000), f"v2:device:{dev_id}:{key_hash}")
                    cur = conn.execute(
                        """INSERT OR IGNORE INTO credentials
                           (credential_id, principal_id, token_hash, label, scopes_json, created_at, last_used_at)
                           VALUES (?, ?, ?, ?, '["owner"]', ?, ?)""",
                        (cred_id, pid, key_hash, str(dev.get("name") or dev_id)[:80], created, last_seen),
                    )
                    summary["devices"] += cur.rowcount

            # 3. Scoped agent tokens from agent-tokens.json (exact key_hash — zero token rotation!)
            agent_tokens_raw = _read_json(src / "agent-tokens.json", [])
            if isinstance(agent_tokens_raw, list):
                for rec in agent_tokens_raw:
                    if not isinstance(rec, dict):
                        continue
                    raw_agent = str(rec.get("agent", "")).strip().lower()
                    key_hash = str(rec.get("key_hash", "")).strip().lower()
                    if not raw_agent or not key_hash:
                        continue
                    agent_id = DEFAULT_LEGACY_ALIAS_MAP.get(raw_agent, raw_agent)
                    created = _parse_ts(rec.get("created_at"), now)
                    _ensure_agent_row(conn, agent_id, created, is_cloud=(agent_id == "dot"))
                    known_agents.add(agent_id)
                    pid = f"agent:{agent_id}"
                    conn.execute(
                        """INSERT OR IGNORE INTO principals
                           (principal_id, role, display_name, agent_id, host_id, meta_json, disabled, created_at)
                           VALUES (?, 'agent', ?, ?, NULL, '{}', 0, ?)""",
                        (pid, agent_id.title(), agent_id, created),
                    )
                    cred_id = ulid_from_timestamp_and_seed(int(created * 1000), f"v2:agent-token:{key_hash}")
                    cur = conn.execute(
                        """INSERT OR IGNORE INTO credentials
                           (credential_id, principal_id, token_hash, label, scopes_json, created_at)
                           VALUES (?, ?, ?, ?, '["agent"]', ?)""",
                        (cred_id, pid, key_hash, str(rec.get("name") or agent_id)[:80], created),
                    )
                    summary["agent_tokens"] += cur.rowcount

            # 4. Auto-presence directory agents.json
            agents_raw = _read_json(src / "agents.json", {})
            if isinstance(agents_raw, dict):
                for raw_agent, info in agents_raw.items():
                    clean_a = str(raw_agent or "").strip().lower()
                    if not clean_a or clean_a in ("unknown", "admin", "session"):
                        continue
                    agent_id = DEFAULT_LEGACY_ALIAS_MAP.get(clean_a, clean_a)
                    if agent_id in (OWNER_AGENT_ID, SYSTEM_AGENT_ID):
                        continue
                    ts = _parse_ts(info.get("last_seen_at") if isinstance(info, dict) else None, now)
                    _ensure_agent_row(conn, agent_id, ts, is_cloud=(agent_id == "dot"))
                    known_agents.add(agent_id)

            # 5. routing.sqlite (hosts, host_catalog, projects, policies, instances, host_app_chats, queued deliveries)
            routing_db = src / "routing.sqlite"
            legacy_project_ids: set[str] = set()
            if routing_db.is_file():
                with closing(_open_ro_sqlite(routing_db)) as rconn:
                    if _table_exists(rconn, "hosts"):
                        for h in rconn.execute("SELECT * FROM hosts").fetchall():
                            hid = str(h["id"])
                            max_mode = str(h["max_mode"] or "read_only")
                            if max_mode not in WORKSPACE_MODES:
                                max_mode = "read_only"
                            seen = float(h["seen"] or now)
                            label = str(h["label"] or hid)
                            conn.execute(
                                """INSERT INTO hosts(host_id, label, max_mode, last_seen_at, meta_json, created_at, updated_at)
                                   VALUES (?, ?, ?, ?, '{}', ?, ?)
                                   ON CONFLICT(host_id) DO UPDATE SET
                                     label = excluded.label,
                                     max_mode = excluded.max_mode,
                                     last_seen_at = MAX(hosts.last_seen_at, excluded.last_seen_at),
                                     updated_at = excluded.updated_at""",
                                (hid, label, max_mode, seen, seen, now),
                            )
                            summary["hosts"] += 1
                            cred_hash = str(h["credential"] or "").strip().lower()
                            if cred_hash:
                                pid = f"host:{hid}"
                                conn.execute(
                                    """INSERT OR IGNORE INTO principals
                                       (principal_id, role, display_name, agent_id, host_id, meta_json, disabled, created_at)
                                       VALUES (?, 'host', ?, NULL, ?, '{}', 0, ?)""",
                                    (pid, label, hid, seen),
                                )
                                cred_id = ulid_from_timestamp_and_seed(int(seen * 1000), f"v2:host:{hid}:{cred_hash}")
                                conn.execute(
                                    """INSERT OR IGNORE INTO credentials
                                       (credential_id, principal_id, token_hash, label, scopes_json, created_at)
                                       VALUES (?, ?, ?, ?, '["host"]', ?)""",
                                    (cred_id, pid, cred_hash, f"host:{hid}", seen),
                                )

                    if _table_exists(rconn, "host_catalog"):
                        for w in rconn.execute("SELECT * FROM host_catalog").fetchall():
                            hid = str(w["host"])
                            slug = str(w["slug"])
                            if not conn.execute("SELECT 1 FROM hosts WHERE host_id = ?", (hid,)).fetchone():
                                continue
                            raw_ind = json.loads(w["indicators"] or "{}") if w["indicators"] else {}
                            if isinstance(raw_ind, dict):
                                ind_list = [str(k)[:40] for k, v in raw_ind.items() if v][:16]
                            elif isinstance(raw_ind, list):
                                ind_list = [str(x)[:40] for x in raw_ind[:16]]
                            else:
                                ind_list = []
                            max_mode = str(w["max_mode"] or "read_only")
                            if max_mode not in WORKSPACE_MODES:
                                max_mode = "read_only"
                            upd = float(w["updated"] or now)
                            conn.execute(
                                """INSERT INTO host_workspaces
                                   (host_id, slug, name, root_label, indicators_json, available, max_mode, updated_at)
                                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                                   ON CONFLICT(host_id, slug) DO UPDATE SET
                                     name = excluded.name,
                                     root_label = excluded.root_label,
                                     indicators_json = excluded.indicators_json,
                                     available = excluded.available,
                                     max_mode = excluded.max_mode,
                                     updated_at = excluded.updated_at""",
                                (
                                    hid,
                                    slug,
                                    str(w["name"] or slug),
                                    str(w["root_label"] or ""),
                                    json.dumps(ind_list),
                                    int(w["available"] or 0),
                                    max_mode,
                                    upd,
                                ),
                            )
                            summary["host_workspaces"] += 1

                    if _table_exists(rconn, "projects"):
                        cols = {r[1] for r in rconn.execute("PRAGMA table_info(projects)").fetchall()}
                        for p in rconn.execute("SELECT * FROM projects").fetchall():
                            pid = str(p["slug"])
                            legacy_project_ids.add(pid)
                            hid = str(p["host"]) if p["host"] else None
                            if hid and not conn.execute("SELECT 1 FROM hosts WHERE host_id = ?", (hid,)).fetchone():
                                hid = None
                            kind = str(p["kind"] or "workspace")
                            if kind not in ("workspace", "discussion"):
                                kind = "workspace"
                            removed = int(p["removed"]) if "removed" in cols else 0
                            auth_epoch = int(p["auth_epoch"]) if "auth_epoch" in cols and p["auth_epoch"] else 1
                            created = float(p["created"] or now)
                            updated = float(p["updated"] or created)
                            conn.execute(
                                """INSERT INTO projects
                                   (project_id, title, host_id, kind, archived, removed, auth_epoch, created_at, updated_at)
                                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                                   ON CONFLICT(project_id) DO UPDATE SET
                                     title = excluded.title,
                                     host_id = excluded.host_id,
                                     kind = excluded.kind,
                                     archived = excluded.archived,
                                     removed = excluded.removed,
                                     auth_epoch = excluded.auth_epoch,
                                     updated_at = excluded.updated_at""",
                                (pid, str(p["title"] or pid), hid, kind, int(p["archived"] or 0), removed, auth_epoch, created, updated),
                            )
                            summary["projects"] += 1
                            team = json.loads(p["team"] or "[]")
                            auth = json.loads(p["auth"] or "{}")
                            team_norm = set()
                            for a in team:
                                aid, _ = _normalize_actor(str(a), known_agents=known_agents, alias_map=DEFAULT_LEGACY_ALIAS_MAP)
                                _ensure_agent_row(conn, aid, updated, is_cloud=(aid == "dot"))
                                known_agents.add(aid)
                                team_norm.add(aid)
                            auth_norm: dict[str, str] = {}
                            for a, mode in (auth.items() if isinstance(auth, dict) else []):
                                aid, _ = _normalize_actor(str(a), known_agents=known_agents, alias_map=DEFAULT_LEGACY_ALIAS_MAP)
                                _ensure_agent_row(conn, aid, updated, is_cloud=(aid == "dot"))
                                known_agents.add(aid)
                                clean_mode = str(mode) if str(mode) in WORKSPACE_MODES else "chat_only"
                                auth_norm[aid] = clean_mode
                            for aid in sorted(team_norm | set(auth_norm.keys())):
                                conn.execute(
                                    """INSERT INTO project_members(project_id, agent_id, in_default_team, workspace_access, updated_at)
                                       VALUES (?, ?, ?, ?, ?)
                                       ON CONFLICT(project_id, agent_id) DO UPDATE SET
                                         in_default_team = excluded.in_default_team,
                                         workspace_access = excluded.workspace_access,
                                         updated_at = excluded.updated_at""",
                                    (pid, aid, 1 if aid in team_norm else 0, auth_norm.get(aid, "chat_only"), updated),
                                )

                    if _table_exists(rconn, "policies"):
                        for pol in rconn.execute("SELECT * FROM policies").fetchall():
                            try:
                                data = json.loads(pol["data"] or "{}")
                            except Exception:
                                data = {}
                            if isinstance(data, dict):
                                policies[(str(pol["project"]), str(pol["room"]))] = data

                    if _table_exists(rconn, "instances"):
                        for inst in rconn.execute("SELECT * FROM instances").fetchall():
                            wid = str(inst["id"])
                            cred_hash = str(inst["credential"] or "").strip().lower()
                            info = json.loads(inst["info"] or "{}") if inst["info"] else {}
                            seen = float(inst["seen"] or now)
                            raw_agent = str(info.get("agent") or wid.split("@", 1)[0]).strip().lower()
                            agent_id, _ = _normalize_actor(raw_agent, known_agents=known_agents, alias_map=DEFAULT_LEGACY_ALIAS_MAP)
                            loc = str(info.get("location") or "local")
                            is_cloud = (loc.lower() == "cloud") or (agent_id == "dot") or ("email" in loc.lower())
                            _ensure_agent_row(conn, agent_id, seen, is_cloud=is_cloud)
                            known_agents.add(agent_id)
                            hid = str(info.get("host") or "").strip() or None
                            if hid and not conn.execute("SELECT 1 FROM hosts WHERE host_id = ?", (hid,)).fetchone():
                                hid = None
                            pid = f"worker:{wid}"
                            conn.execute(
                                """INSERT OR IGNORE INTO principals
                                   (principal_id, role, display_name, agent_id, host_id, meta_json, disabled, created_at, last_seen_at)
                                   VALUES (?, 'worker', ?, ?, ?, '{}', 0, ?, ?)""",
                                (pid, wid, agent_id, hid, seen, seen),
                            )
                            if cred_hash:
                                cred_id = ulid_from_timestamp_and_seed(int(seen * 1000), f"v2:worker:{wid}:{cred_hash}")
                                conn.execute(
                                    """INSERT OR IGNORE INTO credentials
                                       (credential_id, principal_id, token_hash, label, scopes_json, created_at, last_used_at)
                                       VALUES (?, ?, ?, ?, '["worker"]', ?, ?)""",
                                    (cred_id, pid, cred_hash, f"worker:{wid}", seen, seen),
                                )
                            state = str(info.get("state") or "idle")
                            if state not in ("idle", "busy", "offline", "auth_required", "error"):
                                state = "idle"
                            caps = info.get("capabilities") if isinstance(info.get("capabilities"), dict) else {}
                            projects_list = info.get("projects") if isinstance(info.get("projects"), list) and info.get("projects") else ["*"]
                            tel = _normalize_v2_worker_telemetry(info, state)
                            conn.execute(
                                """INSERT INTO workers
                                   (worker_id, agent_id, host_id, principal_id, location, state,
                                    capabilities_json, projects_json, telemetry_json, last_heartbeat_at, created_at, updated_at)
                                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                   ON CONFLICT(worker_id) DO UPDATE SET
                                     capabilities_json = excluded.capabilities_json,
                                     projects_json = excluded.projects_json,
                                     telemetry_json = excluded.telemetry_json,
                                     last_heartbeat_at = MAX(workers.last_heartbeat_at, excluded.last_heartbeat_at),
                                     updated_at = excluded.updated_at""",
                                (
                                    wid,
                                    agent_id,
                                    hid,
                                    pid,
                                    loc,
                                    state,
                                    json.dumps(caps),
                                    json.dumps(projects_list),
                                    json.dumps(tel),
                                    seen,
                                    seen,
                                    now,
                                ),
                            )
                            summary["workers"] += 1

                    if _table_exists(rconn, "host_app_chats"):
                        for hc in rconn.execute("SELECT * FROM host_app_chats").fetchall():
                            hid = str(hc["host"])
                            if not conn.execute("SELECT 1 FROM hosts WHERE host_id = ?", (hid,)).fetchone():
                                continue
                            upd = float(hc["updated"] or now)
                            conn.execute(
                                """INSERT INTO host_app_chats(host_id, data_json, updated_at)
                                   VALUES (?, ?, ?)
                                   ON CONFLICT(host_id) DO UPDATE SET
                                     data_json = excluded.data_json,
                                     updated_at = excluded.updated_at""",
                                (hid, _normalize_v2_app_chats(str(hc["data"] or "{}"), upd), upd),
                            )
                            summary["host_app_chats"] += 1

            # 6. Import every <project>/bus.sqlite
            msg_ulid_by_legacy: dict[tuple[str, int], str] = {}
            chat_ulid_by_key: dict[tuple[str, str], str] = {}
            for entry in sorted(src.iterdir()):
                if not entry.is_dir():
                    continue
                bus_db = entry / "bus.sqlite"
                if not bus_db.is_file():
                    continue
                proj_id = entry.name
                if not conn.execute("SELECT 1 FROM projects WHERE project_id = ?", (proj_id,)).fetchone():
                    conn.execute(
                        """INSERT INTO projects
                           (project_id, title, host_id, kind, archived, removed, auth_epoch, created_at, updated_at)
                           VALUES (?, ?, NULL, 'discussion', 0, 0, 1, ?, ?)""",
                        (proj_id, proj_id, now, now),
                    )
                    summary["projects"] += 1

                with closing(_open_ro_sqlite(bus_db)) as bconn:
                    if _table_exists(bconn, "messages"):
                        rows = bconn.execute("SELECT * FROM messages ORDER BY id ASC").fetchall()
                    else:
                        rows = []
                    # Ensure all chats referenced by messages OR routing policies exist (including empty rooms)
                    thread_ids = sorted(
                        {str(r["thread_id"] or "general") for r in rows}
                        | {room for (p_name, room) in policies if p_name == proj_id}
                    )
                    if thread_ids:
                        for tid in thread_ids:
                            pol = policies.get((proj_id, tid), {})
                            raw_mode = pol.get("membership")
                            if raw_mode in ("inherit", "custom", "all"):
                                mode = str(raw_mode)
                            else:
                                legacy_parts = pol.get("participants") or []
                                mode = "custom" if legacy_parts else "all"
                            autonomy = str(pol.get("autonomy") or "auto")
                            if autonomy not in ("auto", "ask", "manual"):
                                autonomy = "auto"
                            human_bc = 1 if pol.get("human_broadcast", True) else 0
                            max_hops = int(pol.get("max_a2a_hops", 6) or 6)
                            title = str(pol.get("title") or tid)[:120]
                            existing_chat = conn.execute(
                                "SELECT chat_id FROM chats WHERE project_id = ? AND slug = ?",
                                (proj_id, tid),
                            ).fetchone()
                            if existing_chat:
                                chat_id = str(existing_chat["chat_id"])
                            else:
                                first_ts = _parse_ts(
                                    next((r["created_at"] for r in rows if (r["thread_id"] or "general") == tid), None),
                                    now,
                                )
                                chat_id = ulid_from_timestamp_and_seed(int(first_ts * 1000), f"v2:chat:{proj_id}:{tid}")
                                conn.execute(
                                    """INSERT INTO chats
                                       (chat_id, project_id, slug, title, membership_mode, autonomy,
                                        human_broadcast, max_a2a_hops, status, pinned, archived, deleted,
                                        last_seq, last_message_at, created_at, updated_at)
                                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', 0, 0, 0, 0, NULL, ?, ?)""",
                                    (chat_id, proj_id, tid, title, mode, autonomy, human_bc, max_hops, first_ts, now),
                                )
                                summary["chats"] += 1
                            chat_ulid_by_key[(proj_id, tid)] = chat_id
                            if mode == "custom":
                                for part in pol.get("participants") or []:
                                    aid, _ = _normalize_actor(str(part), known_agents=known_agents, alias_map=DEFAULT_LEGACY_ALIAS_MAP)
                                    _ensure_agent_row(conn, aid, now, is_cloud=(aid == "dot"))
                                    known_agents.add(aid)
                                    conn.execute(
                                        """INSERT OR IGNORE INTO chat_members(chat_id, agent_id, is_member, session_epoch, updated_at)
                                           VALUES (?, ?, 1, 0, ?)""",
                                        (chat_id, aid, now),
                                    )

                        # Pass 1: insert messages in chronological order
                        for r in rows:
                            legacy_id = int(r["id"])
                            source_key = f"{proj_id}:{legacy_id}"
                            tid = str(r["thread_id"] or "general")
                            chat_id = chat_ulid_by_key[(proj_id, tid)]
                            ts = _parse_ts(r["created_at"], now)
                            existing_msg = conn.execute(
                                "SELECT message_id FROM messages WHERE legacy_source_key = ?",
                                (source_key,),
                            ).fetchone()
                            if existing_msg:
                                msg_ulid_by_legacy[(proj_id, legacy_id)] = str(existing_msg["message_id"])
                                continue

                            sender_id, legacy_sender = _normalize_actor(
                                str(r["sender"] or ""), known_agents=known_agents, alias_map=DEFAULT_LEGACY_ALIAS_MAP
                            )
                            _ensure_agent_row(conn, sender_id, ts, is_cloud=(sender_id == "dot"))
                            known_agents.add(sender_id)

                            raw_recips = [p.strip() for p in str(r["recipient"] or "all").split(",") if p.strip()]
                            norm_recips: list[str] = []
                            for rr in raw_recips:
                                if rr.lower() == "all":
                                    norm_recips.append("all")
                                else:
                                    nid, _ = _normalize_actor(rr, known_agents=known_agents, alias_map=DEFAULT_LEGACY_ALIAS_MAP)
                                    norm_recips.append(nid)
                            if not norm_recips:
                                norm_recips = ["all"]

                            refs = json.loads(r["refs_json"] or "[]") if r["refs_json"] else []
                            reply_to_id: str | None = None
                            for ref in refs:
                                m = REPLY_REF_RE.match(str(ref).strip())
                                if m:
                                    parent_legacy = int(m.group(1))
                                    reply_to_id = msg_ulid_by_legacy.get((proj_id, parent_legacy))
                                    if reply_to_id:
                                        break

                            kind = str(r["kind"] or "note").strip().lower()
                            if kind not in (
                                "chat", "handoff", "question", "result", "system_event",
                                "proposal", "critique", "instruction", "note",
                            ):
                                kind = "note"
                            meta: dict[str, Any] = {"legacy_id": legacy_id, "legacy_project": proj_id}
                            if legacy_sender:
                                meta["legacy_sender"] = legacy_sender
                            cur_seq = int(
                                conn.execute("SELECT last_seq FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()[0]
                            )
                            next_seq = cur_seq + 1
                            msg_id = ulid_from_timestamp_and_seed(int(ts * 1000), f"v2:msg:{source_key}")
                            conn.execute(
                                """INSERT INTO messages
                                   (message_id, chat_id, seq, sender_id, kind, subject, reply_to_message_id,
                                    recipients_json, mentions_json, body, refs_json, meta_json, legacy_source_key, created_at)
                                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, '[]', ?, ?, ?, ?, ?)""",
                                (
                                    msg_id,
                                    chat_id,
                                    next_seq,
                                    sender_id,
                                    kind,
                                    str(r["subject"] or "")[:160],
                                    reply_to_id,
                                    json.dumps(norm_recips),
                                    str(r["body"] or ""),
                                    json.dumps(refs),
                                    json.dumps(meta),
                                    source_key,
                                    ts,
                                ),
                            )
                            conn.execute(
                                """UPDATE chats
                                   SET last_seq = ?, last_message_at = MAX(COALESCE(last_message_at, 0), ?), updated_at = ?
                                   WHERE chat_id = ?""",
                                (next_seq, ts, now, chat_id),
                            )
                            msg_ulid_by_legacy[(proj_id, legacy_id)] = msg_id
                            summary["messages"] += 1

                    # Seed owner read cursor up to owner's own latest sent message in each chat
                    for (p_key, _tid), cid in chat_ulid_by_key.items():
                        if p_key != proj_id:
                            continue
                        own_row = conn.execute(
                            "SELECT MAX(seq) FROM messages WHERE chat_id = ? AND sender_id = ?",
                            (cid, OWNER_AGENT_ID),
                        ).fetchone()
                        own_seq = int(own_row[0] or 0) if own_row and own_row[0] is not None else 0
                        if own_seq > 0:
                            cur_row = conn.execute(
                                "SELECT last_read_seq FROM read_cursors WHERE principal_id = ? AND chat_id = ?",
                                (OWNER_PRINCIPAL_ID, cid),
                            ).fetchone()
                            prev_seq = int(cur_row["last_read_seq"] or 0) if cur_row else 0
                            if own_seq > prev_seq:
                                conn.execute(
                                    """INSERT INTO read_cursors(principal_id, chat_id, last_read_seq, updated_at)
                                       VALUES (?, ?, ?, ?)
                                       ON CONFLICT(principal_id, chat_id) DO UPDATE SET
                                         last_read_seq = MAX(read_cursors.last_read_seq, excluded.last_read_seq),
                                         updated_at = excluded.updated_at""",
                                    (OWNER_PRINCIPAL_ID, cid, own_seq, now),
                                )
                                summary["read_cursors"] += 1

                    if _table_exists(bconn, "cursors"):
                        for cur_row in bconn.execute("SELECT * FROM cursors").fetchall():
                            raw_agent = str(cur_row["agent"] or "").strip().lower()
                            agent_id, _ = _normalize_actor(raw_agent, known_agents=known_agents, alias_map=DEFAULT_LEGACY_ALIAS_MAP)
                            last_mid = int(cur_row["last_read_id"] or 0)
                            if agent_id == OWNER_AGENT_ID:
                                pid = OWNER_PRINCIPAL_ID
                            else:
                                _ensure_agent_row(conn, agent_id, now, is_cloud=(agent_id == "dot"))
                                known_agents.add(agent_id)
                                pid = f"agent:{agent_id}"
                                conn.execute(
                                    """INSERT OR IGNORE INTO principals
                                       (principal_id, role, display_name, agent_id, host_id, meta_json, disabled, created_at)
                                       VALUES (?, 'agent', ?, ?, NULL, '{}', 0, ?)""",
                                    (pid, agent_id.title(), agent_id, now),
                                )
                            for (p_key, _tid), cid in chat_ulid_by_key.items():
                                if p_key != proj_id:
                                    continue
                                seq_row = conn.execute(
                                    """SELECT MAX(seq) FROM messages
                                       WHERE chat_id = ? AND CAST(json_extract(meta_json, '$.legacy_id') AS INTEGER) <= ?""",
                                    (cid, last_mid),
                                ).fetchone()
                                mapped_seq = int(seq_row[0] or 0) if seq_row and seq_row[0] is not None else 0
                                if mapped_seq > 0:
                                    upd = _parse_ts(cur_row["updated_at"], now)
                                    cur = conn.execute(
                                        """INSERT OR IGNORE INTO read_cursors(principal_id, chat_id, last_read_seq, updated_at)
                                           VALUES (?, ?, ?, ?)""",
                                        (pid, cid, mapped_seq, upd),
                                    )
                                    summary["read_cursors"] += cur.rowcount

                    if _table_exists(bconn, "locks"):
                        for lk in bconn.execute("SELECT * FROM locks WHERE expires_at > ?", (now,)).fetchall():
                            owner_id, _ = _normalize_actor(str(lk["owner"] or ""), known_agents=known_agents, alias_map=DEFAULT_LEGACY_ALIAS_MAP)
                            _ensure_agent_row(conn, owner_id, now, is_cloud=(owner_id == "dot"))
                            known_agents.add(owner_id)
                            acq = _parse_ts(lk["acquired_at"], now)
                            cur = conn.execute(
                                """INSERT OR IGNORE INTO locks(project_id, resource, owner_agent_id, reason, acquired_at, expires_at)
                                   VALUES (?, ?, ?, ?, ?, ?)""",
                                (proj_id, str(lk["resource"]), owner_id, str(lk["reason"] or ""), acq, float(lk["expires_at"])),
                            )
                            summary["locks"] += cur.rowcount

            # 7. Import non-revoked recent queued_offline deliveries -> jobs(state='queued')
            if routing_db.is_file():
                with closing(_open_ro_sqlite(routing_db)) as rconn:
                    if _table_exists(rconn, "deliveries"):
                        cols = {r[1] for r in rconn.execute("PRAGMA table_info(deliveries)").fetchall()}
                        revoked_filter = "AND COALESCE(revoked, 0) = 0" if "revoked" in cols else ""
                        qrows = rconn.execute(
                            f"SELECT * FROM deliveries WHERE state = 'queued_offline' {revoked_filter} ORDER BY id ASC"
                        ).fetchall()
                        for d in qrows:
                            proj_id = str(d["project"])
                            room = str(d["room"])
                            mid_legacy = int(d["mid"])
                            msg_id = msg_ulid_by_legacy.get((proj_id, mid_legacy))
                            chat_id = chat_ulid_by_key.get((proj_id, room))
                            if not msg_id or not chat_id:
                                continue
                            agent_id, _ = _normalize_actor(str(d["agent"]), known_agents=known_agents, alias_map=DEFAULT_LEGACY_ALIAS_MAP)
                            sender_id, _ = _normalize_actor(str(d["sender"]), known_agents=known_agents, alias_map=DEFAULT_LEGACY_ALIAS_MAP)
                            _ensure_agent_row(conn, agent_id, now, is_cloud=(agent_id == "dot"))
                            known_agents.add(agent_id)
                            raw_cap = str(d["max_workspace_access"]) if "max_workspace_access" in cols and d["max_workspace_access"] else "chat_only"
                            ws_cap = min_workspace_mode(raw_cap, raw_cap) if raw_cap in WORKSPACE_MODES else "chat_only"
                            created = float(d["updated"] or now)
                            jid = ulid_from_timestamp_and_seed(int(created * 1000), f"v2:job:{d['id']}")
                            cur = conn.execute(
                                """INSERT OR IGNORE INTO jobs
                                   (job_id, chat_id, project_id, message_id, agent_id, sender_id,
                                    state, queue_expires_at, run_timeout_sec, hops,
                                    workspace_access_cap, auth_epoch, session_epoch, created_at, updated_at)
                                   VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, 1, 0, ?, ?)""",
                                (
                                    jid,
                                    chat_id,
                                    proj_id,
                                    msg_id,
                                    agent_id,
                                    sender_id,
                                    created + cfg.queue_ttl_sec,
                                    cfg.read_write_timeout_sec if ws_cap == "read_write" else cfg.chat_read_timeout_sec,
                                    int(d["hops"] or 0),
                                    ws_cap,
                                    created,
                                    now,
                                ),
                            )
                            summary["queued_jobs"] += cur.rowcount

            # 8. Seed default owner-editable aliases when target agent exists and alias is free
            for alias, target in DEFAULT_SEED_ALIASES.items():
                if conn.execute("SELECT 1 FROM agents WHERE agent_id = ? AND kind = 'agent'", (target,)).fetchone():
                    if not conn.execute("SELECT 1 FROM agents WHERE agent_id = ?", (alias,)).fetchone():
                        cur = conn.execute(
                            "INSERT OR IGNORE INTO agent_aliases(alias, agent_id, created_at) VALUES (?, ?, ?)",
                            (alias, target, now),
                        )
                        summary["aliases"] += cur.rowcount

            total_agents = conn.execute("SELECT count(*) FROM agents WHERE kind != 'system'").fetchone()[0]
            summary["agents"] = int(total_agents)

        return summary
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()
