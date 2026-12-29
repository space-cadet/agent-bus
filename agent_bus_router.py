"""Server-owned routing. Project databases remain the durable message log."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import time
from contextlib import closing, contextmanager

DEFAULT = {
    "autonomy": "auto",
    "participants": [],
    "human_broadcast": True,
    "max_a2a_hops": 6,
}
MODES = ("auto", "ask", "manual")
MEMBERSHIP_MODES = ("inherit", "custom", "all")
PROJECT_KINDS = ("workspace", "discussion")
WORKSPACE_MODES = ("chat_only", "read_only", "read_write")
WORKSPACE_RANK = {"chat_only": 0, "read_only": 1, "read_write": 2}
WORKSPACE_BY_RANK = {0: "chat_only", 1: "read_only", 2: "read_write"}
POLICY_KEYS = set(DEFAULT.keys()) | {"title", "membership"}
TTL = 90
HOST_TTL = 180
LEASE = 240


def _min_workspace_mode(a, b):
    ra = WORKSPACE_RANK.get(a, 0)
    rb = WORKSPACE_RANK.get(b, 0)
    return WORKSPACE_BY_RANK[min(ra, rb)]


def clean_title(value):
    require(isinstance(value, str))
    return " ".join(value.split())[:120]


def slug_from_title(value):
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", str(value).strip().lower()).strip("-")
    if not cleaned:
        cleaned = f"proj-{secrets.token_hex(3)}"
    if not cleaned[0].isalnum():
        cleaned = "p-" + cleaned
    return name(cleaned[:120])


def require(ok, reason="Invalid request"):
    if not ok:
        raise ValueError(reason)


def name(value):
    require(
        isinstance(value, str)
        and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_@.:-]{0,159}", value)
    )
    return value


def project_name(value):
    return "*" if value == "*" else name(value)


def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


def _clean_short(value, limit=120):
    if value is None:
        return ""
    text = " ".join(str(value).split())
    return text[:limit]


def _opt_float(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num or num in (float("inf"), float("-inf")):
        return None
    return num


def _opt_int(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _sanitize_usage(raw):
    if not isinstance(raw, dict):
        return None
    out = {}
    for k in (
        "input_tokens",
        "output_tokens",
        "thinking_tokens",
        "cache_read_tokens",
        "cache_creation_tokens",
        "total_tokens",
    ):
        v = _opt_int(raw.get(k))
        if v is not None and v >= 0:
            out[k] = v
    cost = _opt_float(raw.get("cost_usd"))
    if cost is not None and cost >= 0:
        out["cost_usd"] = round(cost, 6)
    return out or None


def _sanitize_activity(raw):
    if not isinstance(raw, dict):
        return None
    out = {}
    for k in ("project", "thread_id", "sender", "workspace_access", "model", "effort", "phase"):
        v = _clean_short(raw.get(k), 120)
        if v:
            out[k] = v
    mid = _opt_int(raw.get("message_id"))
    if mid is not None and mid > 0:
        out["message_id"] = mid
    started = _opt_float(raw.get("started_at"))
    if started is not None and started > 0:
        out["started_at"] = started
    return out or None


def _sanitize_last_turn(raw):
    if not isinstance(raw, dict):
        return None
    out = {}
    for k in ("project", "thread_id", "model", "effort", "status"):
        v = _clean_short(raw.get(k), 120)
        if v:
            out[k] = v
    err = _clean_short(raw.get("error"), 180)
    if err:
        out["error"] = err
    mid = _opt_int(raw.get("message_id"))
    if mid is not None and mid > 0:
        out["message_id"] = mid
    dur = _opt_float(raw.get("duration_sec"))
    if dur is not None and dur >= 0:
        out["duration_sec"] = round(dur, 2)
    finished = _opt_float(raw.get("finished_at"))
    if finished is not None and finished > 0:
        out["finished_at"] = finished
    usage = _sanitize_usage(raw.get("usage"))
    if usage:
        out["usage"] = usage
    return out or None


def _sanitize_quota_item(raw):
    if not isinstance(raw, dict):
        return None
    label = _clean_short(raw.get("label"), 60)
    if not label:
        return None
    item = {"label": label}
    pct = _opt_float(raw.get("used_percent"))
    if pct is not None:
        item["used_percent"] = round(max(0.0, min(100.0, pct)), 1)
    win = _opt_int(raw.get("window_mins"))
    if win is not None and win > 0:
        item["window_mins"] = win
    resets = _opt_float(raw.get("resets_at"))
    if resets is not None and resets > 0:
        item["resets_at"] = resets
    rem = _clean_short(raw.get("remaining"), 60)
    if rem:
        item["remaining"] = rem
    status = _clean_short(raw.get("status"), 40)
    if status:
        item["status"] = status
    return item


def _sanitize_usage_summary(raw):
    if not isinstance(raw, dict):
        return None
    out = {}
    for k in (
        "total_tokens",
        "lifetime_tokens",
        "peak_daily_tokens",
        "streak_days",
        "total_sessions",
        "total_messages",
    ):
        v = _opt_int(raw.get(k))
        if v is not None and v >= 0:
            out[k] = v
    for k in ("last_computed_date", "note", "source"):
        v = _clean_short(raw.get(k), 120)
        if v:
            out[k] = v
    updated = _opt_float(raw.get("updated_at"))
    if updated is not None and updated > 0:
        out["updated_at"] = updated
    return out or None


def _sanitize_telemetry(raw, existing=None):
    if not isinstance(raw, dict):
        return existing if isinstance(existing, dict) else None
    out = dict(existing) if isinstance(existing, dict) else {}
    if "models" in raw and isinstance(raw["models"], list):
        models = []
        seen = set()
        for m in raw["models"][:60]:
            s = _clean_short(m, 100)
            if s and s not in seen:
                seen.add(s)
                models.append(s)
            if len(models) >= 40:
                break
        out["models"] = models
    if "default_model" in raw:
        out["default_model"] = _clean_short(raw.get("default_model"), 100)
    if "models_source" in raw:
        out["models_source"] = _clean_short(raw.get("models_source"), 60)
    if "models_updated_at" in raw:
        v = _opt_float(raw.get("models_updated_at"))
        if v is not None and v > 0:
            out["models_updated_at"] = v
    if "quotas" in raw and isinstance(raw["quotas"], list):
        quotas = []
        for q in raw["quotas"][:12]:
            clean = _sanitize_quota_item(q)
            if clean:
                quotas.append(clean)
            if len(quotas) >= 10:
                break
        out["quotas"] = quotas
    if "plan" in raw:
        out["plan"] = _clean_short(raw.get("plan"), 40)
    if "ordinary_usage_allowed" in raw:
        v = raw.get("ordinary_usage_allowed")
        out["ordinary_usage_allowed"] = v if isinstance(v, bool) else None
    if "credits_balance" in raw:
        out["credits_balance"] = _clean_short(raw.get("credits_balance"), 40)
    if "quota_source" in raw:
        out["quota_source"] = _clean_short(raw.get("quota_source"), 60)
    if "quota_updated_at" in raw:
        v = _opt_float(raw.get("quota_updated_at"))
        if v is not None and v > 0:
            out["quota_updated_at"] = v
    if "usage_summary" in raw:
        us = _sanitize_usage_summary(raw.get("usage_summary"))
        if us:
            out["usage_summary"] = us
        else:
            out.pop("usage_summary", None)
    if "probe_error" in raw:
        err = _clean_short(raw.get("probe_error"), 180)
        if err:
            out["probe_error"] = err
        else:
            out.pop("probe_error", None)
    out["updated_at"] = _opt_float(raw.get("updated_at")) or time.time()
    return out or None


class Router:
    def __init__(self, base, projects, mentions):
        self.base, self.mentions = base, mentions
        self._db_lock = threading.RLock()
        base.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.base / "routing.sqlite", timeout=10)) as init_c:
            init_c.execute("PRAGMA busy_timeout=10000")
            init_c.execute("PRAGMA journal_mode=WAL")
        with self.db() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS instances(
                id TEXT PRIMARY KEY, credential TEXT, info TEXT, seen REAL);
            CREATE TABLE IF NOT EXISTS bindings(
                agent TEXT, host TEXT, project TEXT, room TEXT, target TEXT,
                PRIMARY KEY(agent,host,project,room));
            CREATE TABLE IF NOT EXISTS policies(
                project TEXT, room TEXT, data TEXT, PRIMARY KEY(project,room));
            CREATE TABLE IF NOT EXISTS offsets(project TEXT PRIMARY KEY, last INTEGER);
            CREATE TABLE IF NOT EXISTS deliveries(
                id INTEGER PRIMARY KEY, project TEXT, room TEXT, mid INTEGER,
                sender TEXT, agent TEXT, kind TEXT, parent INTEGER, hops INTEGER,
                state TEXT, owner TEXT, lease TEXT, expires REAL, updated REAL,
                error TEXT, reply INTEGER, max_workspace_access TEXT,
                workspace_access TEXT, revoked INTEGER NOT NULL DEFAULT 0,
                cancel_notified INTEGER NOT NULL DEFAULT 0,
                UNIQUE(project,mid,agent));
            CREATE TABLE IF NOT EXISTS attempts(project TEXT, room TEXT, started REAL);
            CREATE INDEX IF NOT EXISTS rate ON attempts(project,room,started);
            CREATE INDEX IF NOT EXISTS queue ON deliveries(agent,state,id);
            CREATE TABLE IF NOT EXISTS hosts(
                id TEXT PRIMARY KEY, label TEXT, credential TEXT,
                max_mode TEXT, seen REAL);
            CREATE TABLE IF NOT EXISTS host_catalog(
                host TEXT, slug TEXT, name TEXT, root_label TEXT, indicators TEXT,
                available INTEGER, max_mode TEXT, updated REAL,
                PRIMARY KEY(host,slug));
            CREATE TABLE IF NOT EXISTS projects(
                slug TEXT PRIMARY KEY, title TEXT, host TEXT, kind TEXT,
                archived INTEGER, team TEXT, auth TEXT,
                created REAL, updated REAL, removed INTEGER NOT NULL DEFAULT 0,
                auth_epoch INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS host_app_chats(
                host TEXT PRIMARY KEY, data TEXT, updated REAL);
            CREATE TABLE IF NOT EXISTS host_commands(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                host TEXT, app TEXT, action TEXT, payload TEXT,
                state TEXT, result TEXT, error TEXT,
                created REAL, updated REAL, expires REAL);
            CREATE INDEX IF NOT EXISTS idx_host_commands_poll
                ON host_commands(host, state, id);
            """)
            proj_cols = {r[1] for r in c.execute("PRAGMA table_info(projects)")}
            if "removed" not in proj_cols:
                c.execute("ALTER TABLE projects ADD COLUMN removed INTEGER NOT NULL DEFAULT 0")
            if "auth_epoch" not in proj_cols:
                c.execute("ALTER TABLE projects ADD COLUMN auth_epoch INTEGER NOT NULL DEFAULT 1")
            deliv_cols = {r[1] for r in c.execute("PRAGMA table_info(deliveries)")}
            if "max_workspace_access" not in deliv_cols:
                c.execute("ALTER TABLE deliveries ADD COLUMN max_workspace_access TEXT")
                # Pre-migration queued rows on registered projects must not silently acquire
                # elevated permissions later; cap them conservatively at chat_only.
                c.execute(
                    """UPDATE deliveries SET max_workspace_access='chat_only'
                       WHERE max_workspace_access IS NULL
                         AND state='queued_offline'
                         AND project IN (SELECT slug FROM projects)"""
                )
            if "workspace_access" not in deliv_cols:
                c.execute("ALTER TABLE deliveries ADD COLUMN workspace_access TEXT")
            if "revoked" not in deliv_cols:
                c.execute("ALTER TABLE deliveries ADD COLUMN revoked INTEGER NOT NULL DEFAULT 0")
            if "cancel_notified" not in deliv_cols:
                c.execute("ALTER TABLE deliveries ADD COLUMN cancel_notified INTEGER NOT NULL DEFAULT 0")
            # Establish the first installation boundary without waking historical chats.
            for project in projects:
                if not c.execute(
                    "SELECT 1 FROM offsets WHERE project=?", (project,)
                ).fetchone():
                    with self.messages(project) as m:
                        last = m.execute(
                            "SELECT coalesce(max(id),0) FROM messages"
                        ).fetchone()[0]
                    c.execute("INSERT INTO offsets VALUES(?,?)", (project, last))

    @contextmanager
    def db(self, write=True):
        with self._db_lock:
            with closing(sqlite3.connect(self.base / "routing.sqlite", timeout=10)) as c, c:
                c.row_factory = sqlite3.Row
                c.execute("PRAGMA busy_timeout=10000")
                if write:
                    c.execute("BEGIN IMMEDIATE")
                yield c

    @contextmanager
    def messages(self, project):
        path = self.base / project / "bus.sqlite"
        require(path.resolve().parent.parent == self.base.resolve(), "Invalid project")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as m:
            m.row_factory = sqlite3.Row
            yield m

    def authenticate(self, iid, token):
        with self.db(write=False) as c:
            row = c.execute(
                "SELECT credential FROM instances WHERE id=?", (iid,)
            ).fetchone()
            return bool(row and hmac.compare_digest(row[0], digest(token)))

    def register_host(self, data):
        with self.db() as c:
            hid = name(data["host_id"])
            require(
                not c.execute("SELECT 1 FROM hosts WHERE id=?", (hid,)).fetchone(),
                "Host already enrolled; use its credential",
            )
            label = clean_title(str(data.get("label") or hid)) or hid
            max_mode = str(data.get("max_mode") or "read_only")
            require(max_mode in WORKSPACE_MODES, "Invalid host max_mode")
            key = secrets.token_urlsafe(32)
            c.execute(
                "INSERT INTO hosts VALUES(?,?,?,?,?)",
                (hid, label, digest(key), max_mode, time.time()),
            )
            return {"host_id": hid, "label": label, "max_mode": max_mode, "credential": key}

    def authenticate_host(self, host_id, token):
        if not token:
            return False
        with self.db(write=False) as c:
            row = c.execute(
                "SELECT credential FROM hosts WHERE id=?", (host_id,)
            ).fetchone()
            return bool(row and hmac.compare_digest(row[0], digest(token)))

    def sync_host_catalog(self, host_id, data):
        name(host_id)
        projects = data.get("projects")
        require(isinstance(projects, list), "projects must be a list")
        max_mode = str(data.get("max_mode") or "read_only")
        require(max_mode in WORKSPACE_MODES, "Invalid host max_mode")
        now = time.time()
        normalized = []
        for entry in projects:
            require(isinstance(entry, dict), "Invalid catalog entry")
            slug = name(entry["slug"])
            title = clean_title(str(entry.get("name") or slug)) or slug
            root_label = clean_title(str(entry.get("root_label") or ""))[:40]
            entry_mode = str(entry.get("max_mode") or max_mode)
            require(entry_mode in WORKSPACE_MODES, "Invalid project max_mode")
            indicators = entry.get("indicators") or {}
            require(isinstance(indicators, dict), "Invalid indicators")
            clean_ind = {
                str(k)[:40]: bool(v)
                for k, v in list(indicators.items())[:16]
            }
            available = 1 if entry.get("available") is True else 0
            normalized.append((host_id, slug, title, root_label, json.dumps(clean_ind), available, entry_mode, now))
        with self.db() as c:
            row = c.execute("SELECT label FROM hosts WHERE id=?", (host_id,)).fetchone()
            require(row is not None, "Unknown host")
            label = clean_title(str(data.get("label") or row["label"])) or host_id
            c.execute(
                "UPDATE hosts SET label=?, max_mode=?, seen=? WHERE id=?",
                (label, max_mode, now, host_id),
            )
            c.execute("DELETE FROM host_catalog WHERE host=?", (host_id,))
            c.executemany(
                "INSERT INTO host_catalog VALUES(?,?,?,?,?,?,?,?)",
                normalized,
            )
            # Enforce lowered host ceilings or newly unavailable workspaces immediately
            # against both active in-flight deliveries and already-queued deliveries.
            new_by_slug = {entry[1]: (entry[5], entry[6]) for entry in normalized}
            for prow in c.execute(
                "SELECT slug, auth, auth_epoch FROM projects WHERE host=? AND kind='workspace' AND removed=0",
                (host_id,),
            ).fetchall():
                slug = prow["slug"]
                auth = json.loads(prow["auth"])
                avail, cat_mode = new_by_slug.get(slug, (0, max_mode))
                eff_modes = {
                    a: (_min_workspace_mode(m, cat_mode) if avail else "chat_only")
                    for a, m in auth.items()
                }
                revoked_ids = self._enforce_downgrades(
                    c, slug, eff_modes, now, reason="Workspace access revoked by host ceiling"
                )
                if revoked_ids:
                    c.execute(
                        "UPDATE projects SET auth_epoch=auth_epoch+1, updated=? WHERE slug=?",
                        (now, slug),
                    )
        return {"ok": True, "host_id": host_id, "count": len(normalized)}

    @staticmethod
    def _enforce_downgrades(c, project, new_effective_modes, now, reason="Workspace access revoked"):
        """Revoke active in-flight deliveries and clamp queued deliveries that exceed new_effective_modes."""
        revoked_ids = []
        active_rows = c.execute(
            """SELECT id, agent, workspace_access FROM deliveries
               WHERE project=? AND state IN ('sent','delivered','processing')
                 AND revoked=0 AND (expires IS NULL OR expires>?)""",
            (project, now),
        ).fetchall()
        for r in active_rows:
            granted = r["workspace_access"] or "chat_only"
            allowed = new_effective_modes.get(r["agent"], "chat_only")
            if WORKSPACE_RANK.get(granted, 0) > WORKSPACE_RANK.get(allowed, 0):
                c.execute(
                    """UPDATE deliveries
                       SET revoked=1, cancel_notified=0, state='failed',
                           error=?, lease=NULL, expires=0, updated=?
                       WHERE id=?""",
                    (reason, now, r["id"]),
                )
                revoked_ids.append(r["id"])
        queued_rows = c.execute(
            """SELECT id, agent, max_workspace_access FROM deliveries
               WHERE project=? AND state='queued_offline' AND revoked=0""",
            (project,),
        ).fetchall()
        for r in queued_rows:
            cur_cap = r["max_workspace_access"]
            allowed = new_effective_modes.get(r["agent"], "chat_only")
            if cur_cap in WORKSPACE_RANK:
                new_cap = _min_workspace_mode(cur_cap, allowed)
                if new_cap != cur_cap:
                    c.execute(
                        "UPDATE deliveries SET max_workspace_access=?, updated=? WHERE id=?",
                        (new_cap, now, r["id"]),
                    )
            elif cur_cap is None or cur_cap == "legacy":
                c.execute(
                    "UPDATE deliveries SET max_workspace_access='chat_only', updated=? WHERE id=?",
                    (now, r["id"]),
                )
        return revoked_ids

    @staticmethod
    def _host_online(seen, now=None):
        now_t = time.time() if now is None else now
        return (now_t - float(seen or 0)) < HOST_TTL

    @classmethod
    def _project_row_to_dict(cls, c, row, now=None):
        if not row:
            return None
        now_t = time.time() if now is None else now
        slug = row["slug"]
        kind = row["kind"]
        host = row["host"] or ""
        team = json.loads(row["team"])
        auth = json.loads(row["auth"])
        available = True
        host_online = True
        indicators = {}
        max_mode = "chat_only"
        if kind == "workspace":
            hrow = c.execute("SELECT label, max_mode, seen FROM hosts WHERE id=?", (host,)).fetchone()
            crow = c.execute(
                "SELECT name, indicators, available, max_mode FROM host_catalog WHERE host=? AND slug=?",
                (host, slug),
            ).fetchone()
            host_online = bool(hrow and cls._host_online(hrow["seen"], now_t))
            if crow:
                indicators = json.loads(crow["indicators"])
                max_mode = crow["max_mode"]
                available = bool(crow["available"]) and host_online
            else:
                available = False
                max_mode = hrow["max_mode"] if hrow else "read_only"
        effective_auth = {}
        for a, m in auth.items():
            if kind == "workspace":
                effective_auth[a] = _min_workspace_mode(m, max_mode)
            else:
                effective_auth[a] = "chat_only"
        return {
            "slug": slug,
            "title": row["title"] or slug,
            "host": host,
            "kind": kind,
            "archived": bool(row["archived"]),
            "default_team": team,
            "workspace_auth": auth,
            "effective_workspace_auth": effective_auth,
            "auth_epoch": int(row["auth_epoch"] or 1),
            "available": available,
            "host_online": host_online,
            "max_mode": max_mode,
            "indicators": indicators,
            "registered": True,
            "created_at": row["created"],
            "updated_at": row["updated"],
        }

    @classmethod
    def _unregistered_project_meta(cls, c, slug, now=None):
        now_t = time.time() if now is None else now
        rows = c.execute(
            """SELECT hc.host, hc.name, hc.indicators, hc.available, hc.max_mode, h.seen
               FROM host_catalog hc
               LEFT JOIN hosts h ON h.id = hc.host
               WHERE hc.slug=?
               ORDER BY hc.available DESC, h.seen DESC
               LIMIT 1""",
            (slug,),
        ).fetchall()
        if not rows:
            return None
        r = rows[0]
        host_online = bool(r["seen"] is not None and cls._host_online(r["seen"], now_t))
        return {
            "slug": slug,
            "title": slug,
            "host": r["host"],
            "kind": "workspace",
            "archived": False,
            "default_team": [],
            "workspace_auth": {},
            "effective_workspace_auth": {},
            "auth_epoch": 0,
            "available": bool(r["available"]) and host_online,
            "host_online": host_online,
            "max_mode": r["max_mode"] or "read_only",
            "indicators": json.loads(r["indicators"]) if r["indicators"] else {},
            "registered": False,
        }

    def get_project(self, slug):
        name(slug)
        with self.db(write=False) as c:
            row = c.execute(
                "SELECT * FROM projects WHERE slug=? AND removed=0", (slug,)
            ).fetchone()
            return self._project_row_to_dict(c, row)

    def removed_projects(self):
        with self.db(write=False) as c:
            return {
                r["slug"]
                for r in c.execute("SELECT slug FROM projects WHERE removed=1")
            }

    def catalog(self):
        now = time.time()
        with self.db(write=False) as c:
            hosts_map = {}
            hosts_out = []
            for h in c.execute("SELECT id, label, max_mode, seen FROM hosts ORDER BY id"):
                age = int(max(0.0, now - float(h["seen"] or 0)))
                online = self._host_online(h["seen"], now)
                info = {
                    "host_id": h["id"],
                    "label": h["label"],
                    "max_mode": h["max_mode"],
                    "age_sec": age,
                    "online": online,
                }
                hosts_map[h["id"]] = info
                hosts_out.append(info)

            reg_rows = list(c.execute("SELECT * FROM projects WHERE removed=0 ORDER BY slug"))
            reg_slugs = {r["slug"] for r in reg_rows}
            projects_out = [self._project_row_to_dict(c, r, now) for r in reg_rows]

            discovered_out = []
            for d in c.execute("SELECT * FROM host_catalog ORDER BY host, slug"):
                hinfo = hosts_map.get(d["host"], {})
                host_online = bool(hinfo.get("online"))
                discovered_out.append(
                    {
                        "host": d["host"],
                        "host_label": hinfo.get("label", d["host"]),
                        "slug": d["slug"],
                        "name": d["name"],
                        "root_label": d["root_label"] or "",
                        "indicators": json.loads(d["indicators"]),
                        "available": bool(d["available"]) and host_online,
                        "dir_available": bool(d["available"]),
                        "host_online": host_online,
                        "max_mode": d["max_mode"],
                        "registered": d["slug"] in reg_slugs,
                    }
                )
            return {
                "hosts": hosts_out,
                "discovered": discovered_out,
                "projects": projects_out,
            }

    @staticmethod
    def _validate_team_and_auth(team, auth, kind, host_max_mode="read_only"):
        require(isinstance(team, list), "default_team must be a list")
        clean_team = []
        for agent in team:
            a = name(agent)
            if a not in clean_team:
                clean_team.append(a)
        require(isinstance(auth, dict), "workspace_auth must be an object")
        clean_auth = {}
        for agent, mode in auth.items():
            a = name(agent)
            m = str(mode)
            require(m in WORKSPACE_MODES, "Invalid workspace_auth mode")
            if kind == "discussion" and m != "chat_only":
                raise ValueError("Discussion-only projects cannot grant workspace access")
            if WORKSPACE_RANK[m] > WORKSPACE_RANK.get(host_max_mode, 1):
                raise ValueError(f"Host capability ceiling ({host_max_mode}) does not allow {m}")
            clean_auth[a] = m
        return clean_team, clean_auth

    def register_project(self, data):
        kind = str(data.get("kind") or "workspace")
        require(kind in PROJECT_KINDS, "Invalid project kind")
        now = time.time()
        with self.db() as c:
            if kind == "workspace":
                slug = name(data["slug"])
                req_host = data.get("host")
                if req_host:
                    req_host = name(req_host)
                    crow = c.execute(
                        "SELECT * FROM host_catalog WHERE host=? AND slug=?",
                        (req_host, slug),
                    ).fetchone()
                else:
                    crows = c.execute(
                        "SELECT * FROM host_catalog WHERE slug=?", (slug,)
                    ).fetchall()
                    require(len(crows) <= 1, "Multiple hosts advertise this slug; specify host")
                    crow = crows[0] if crows else None
                require(crow is not None, "Workspace project not discovered by any host")
                host = crow["host"]
                title = clean_title(str(data.get("title") or crow["name"] or slug)) or slug
                host_max = crow["max_mode"]
                team = data.get("default_team", [])
                raw_auth = data.get("workspace_auth")
                if raw_auth is None:
                    # Newly registered workspace projects default safely to read_only (capped by host ceiling),
                    # never read_write until explicitly enabled by the user.
                    default_mode = "read_only" if WORKSPACE_RANK.get(host_max, 0) >= WORKSPACE_RANK["read_only"] else "chat_only"
                    raw_auth = {a: default_mode for a in (team if isinstance(team, list) else [])}
                clean_team, clean_auth = self._validate_team_and_auth(team, raw_auth, kind, host_max)
            else:
                title = clean_title(str(data.get("title") or data.get("slug") or ""))
                require(bool(title), "title is required")
                slug = name(data["slug"]) if data.get("slug") else slug_from_title(title)
                host = ""
                team = data.get("default_team", [])
                raw_auth = data.get("workspace_auth") or {}
                clean_team, clean_auth = self._validate_team_and_auth(team, raw_auth, kind, "chat_only")
            existing = c.execute(
                "SELECT removed, auth_epoch FROM projects WHERE slug=?", (slug,)
            ).fetchone()
            require(
                not existing or int(existing["removed"]) == 1,
                "Project already registered",
            )
            if existing:
                next_epoch = int(existing["auth_epoch"] or 1) + 1
                c.execute(
                    """UPDATE projects
                       SET title=?, host=?, kind=?, archived=0, team=?, auth=?, updated=?, removed=0, auth_epoch=?
                       WHERE slug=?""",
                    (title, host, kind, json.dumps(clean_team), json.dumps(clean_auth), now, next_epoch, slug),
                )
            else:
                c.execute(
                    "INSERT INTO projects VALUES(?,?,?,?,?,?,?,?,?,0,1)",
                    (slug, title, host, kind, 0, json.dumps(clean_team), json.dumps(clean_auth), now, now),
                )
            row = c.execute("SELECT * FROM projects WHERE slug=?", (slug,)).fetchone()
            return self._project_row_to_dict(c, row, now)

    def update_project(self, slug, patch):
        name(slug)
        require(isinstance(patch, dict))
        allowed = {"title", "archived", "default_team", "workspace_auth"}
        require(not patch.keys() - allowed, "Unknown project field")
        now = time.time()
        with self.db() as c:
            row = c.execute(
                "SELECT * FROM projects WHERE slug=? AND removed=0", (slug,)
            ).fetchone()
            if not row:
                raise LookupError(f"Project not registered: {slug}")
            title = row["title"]
            archived = int(row["archived"])
            team = json.loads(row["team"])
            old_auth = json.loads(row["auth"])
            auth = dict(old_auth)
            host_max = "read_only"
            if row["kind"] == "workspace":
                crow = c.execute(
                    "SELECT max_mode FROM host_catalog WHERE host=? AND slug=?",
                    (row["host"], slug),
                ).fetchone()
                if crow:
                    host_max = crow["max_mode"]
            if "title" in patch:
                title = clean_title(patch["title"])
                require(bool(title), "title cannot be empty")
            if "archived" in patch:
                require(type(patch["archived"]) is bool, "archived must be boolean")
                archived = 1 if patch["archived"] else 0
            if "default_team" in patch:
                team = patch["default_team"]
            if "workspace_auth" in patch:
                auth = patch["workspace_auth"]
                clean_team, clean_auth = self._validate_team_and_auth(team, auth, row["kind"], host_max)
            else:
                # Preserve existing workspace_auth when editing unrelated fields even if
                # the host ceiling was lowered after workspace_auth was saved.
                clean_team, _ = self._validate_team_and_auth(team, {}, row["kind"], host_max)
                clean_auth = old_auth
            auth_changed = clean_auth != old_auth
            next_epoch = int(row["auth_epoch"] or 1) + (1 if auth_changed else 0)
            c.execute(
                "UPDATE projects SET title=?, archived=?, team=?, auth=?, updated=?, auth_epoch=? WHERE slug=?",
                (title, archived, json.dumps(clean_team), json.dumps(clean_auth), now, next_epoch, slug),
            )
            if auth_changed:
                eff_modes = {
                    a: (_min_workspace_mode(m, host_max) if row["kind"] == "workspace" else "chat_only")
                    for a, m in clean_auth.items()
                }
                self._enforce_downgrades(c, slug, eff_modes, now, reason="Workspace access revoked")
            if "default_team" in patch:
                self._revoke_ineligible_deliveries(c, slug, now=now, reason="Removed from project team")
            updated = c.execute("SELECT * FROM projects WHERE slug=?", (slug,)).fetchone()
            return self._project_row_to_dict(c, updated, now)

    def unregister_project(self, slug):
        name(slug)
        now = time.time()
        with self.db() as c:
            # Tombstone the registration instead of deleting the row so routing stays
            # suspended, legacy workspace fallbacks cannot re-enable read access, and
            # the removed project does not reappear in Hub as a legacy project.
            cur = c.execute(
                """UPDATE projects
                   SET removed=1, archived=1, team='[]', auth='{}',
                       auth_epoch=auth_epoch+1, updated=?
                   WHERE slug=? AND removed=0""",
                (now, slug),
            )
            if cur.rowcount > 0:
                self._enforce_downgrades(c, slug, {}, now, reason="Project removed from Agent Hub")
                self._revoke_ineligible_deliveries(c, slug, now=now, reason="Project removed from Agent Hub")
            return {"ok": True, "slug": slug, "removed": cur.rowcount > 0, "files_untouched": True}

    @staticmethod
    def _build_room_policy(is_registered, data=None):
        data = data or {}
        policy = dict(DEFAULT)
        policy["title"] = clean_title(str(data.get("title") or ""))
        policy["autonomy"] = data.get("autonomy", "auto")
        require(policy["autonomy"] in MODES)
        membership = data.get("membership")
        if membership is None:
            if "participants" in data:
                # Explicitly passing `participants` (including `[]`) selects custom membership.
                membership = "custom"
            else:
                membership = "inherit" if is_registered else "all"
        require(membership in MEMBERSHIP_MODES, "Invalid membership mode")
        policy["membership"] = membership
        if "participants" in data:
            require(isinstance(data["participants"], list))
            policy["participants"] = [name(a) for a in data["participants"]]
        else:
            policy["participants"] = []
        return policy

    def _thread_has_messages(self, project, room):
        db_path = self.base / project / "bus.sqlite"
        if not db_path.is_file():
            return False
        with self.messages(project) as m:
            return bool(
                m.execute(
                    "SELECT 1 FROM messages WHERE thread_id=? LIMIT 1", (room,)
                ).fetchone()
            )

    def create_thread(self, project, data):
        name(project)
        require(isinstance(data, dict))
        tid = name(data["thread_id"]) if data.get("thread_id") else f"chat-{secrets.token_hex(4)}"
        with self.db() as c:
            if self.has_explicit_policy(c, project, tid) or self._thread_has_messages(project, tid):
                raise ValueError("Thread already exists")
            is_reg = bool(
                c.execute(
                    "SELECT 1 FROM projects WHERE slug=? AND removed=0", (project,)
                ).fetchone()
            )
            policy = self._build_room_policy(is_reg, data)
            c.execute(
                "INSERT INTO policies VALUES(?,?,?)",
                (project, tid, json.dumps(policy)),
            )
            return {"project": project, "thread_id": tid, "policy": policy}

    def ensure_room_seeded(self, project, room, title=""):
        name(project)
        name(room)
        with self.db() as c:
            if self.has_explicit_policy(c, project, room):
                return False
            if not c.execute(
                "SELECT 1 FROM projects WHERE slug=? AND removed=0", (project,)
            ).fetchone():
                return False
            policy = self._build_room_policy(True, {"title": title})
            c.execute(
                "INSERT INTO policies VALUES(?,?,?)",
                (project, room, json.dumps(policy)),
            )
            return True

    @staticmethod
    def _is_project_removed(c, project):
        row = c.execute(
            "SELECT removed FROM projects WHERE slug=?", (project,)
        ).fetchone()
        return bool(row and int(row["removed"]) == 1)

    @classmethod
    def _revoke_ineligible_deliveries(cls, c, project, room=None, now=None, reason="Removed from room"):
        """Revoke active in-flight deliveries whose agent is no longer an eligible room member."""
        now_t = time.time() if now is None else now
        if room is not None:
            active_rows = c.execute(
                """SELECT id, room, agent FROM deliveries
                   WHERE project=? AND room=? AND state IN ('sent','delivered','processing')
                     AND revoked=0 AND (expires IS NULL OR expires>?)""",
                (project, room, now_t),
            ).fetchall()
        else:
            active_rows = c.execute(
                """SELECT id, room, agent FROM deliveries
                   WHERE project=? AND state IN ('sent','delivered','processing')
                     AND revoked=0 AND (expires IS NULL OR expires>?)""",
                (project, now_t),
            ).fetchall()
        revoked_ids = []
        proj_removed = cls._is_project_removed(c, project)
        for r in active_rows:
            pol = cls.policy(c, project, r["room"])
            members = cls._effective_members(c, project, pol, {r["agent"]})
            if proj_removed or pol.get("autonomy") != "auto" or r["agent"] not in members:
                c.execute(
                    """UPDATE deliveries
                       SET revoked=1, cancel_notified=0, state='failed',
                           error=?, lease=NULL, expires=0, updated=?
                       WHERE id=?""",
                    (reason, now_t, r["id"]),
                )
                revoked_ids.append(r["id"])
        return revoked_ids

    def can_agent_post(self, project, room, agent):
        """Revalidate whether an agent is currently authorized to post in (project, room)."""
        name(project)
        name(room)
        name(agent)
        with self.db(write=False) as c:
            if self._is_project_removed(c, project):
                return False, "Project removed from Agent Hub"
            policy = self.policy(c, project, room)
            members = self._effective_members(c, project, policy, {agent})
            if agent not in members:
                return False, "Agent is no longer an authorized member of this room"
            return True, ""

    @staticmethod
    def _effective_members(c, project, policy, eligible_agents):
        if Router._is_project_removed(c, project):
            return set()
        mode = policy.get("membership")
        if mode == "inherit":
            row = c.execute(
                "SELECT team FROM projects WHERE slug=? AND removed=0", (project,)
            ).fetchone()
            return set(json.loads(row["team"])) if row else set()
        if mode == "custom":
            return set(policy.get("participants") or [])
        if mode == "all":
            return set(eligible_agents)
        # Legacy policy rows without explicit `membership` preserve original behavior.
        participants = policy.get("participants") or []
        return set(participants) if participants else set(eligible_agents)

    @staticmethod
    def _workspace_access_and_epoch(c, project, agent, host):
        row = c.execute(
            "SELECT kind, host, auth, removed, auth_epoch FROM projects WHERE slug=?",
            (project,),
        ).fetchone()
        if not row:
            return None, None
        epoch = int(row["auth_epoch"] or 1)
        if int(row["removed"]) == 1 or row["kind"] != "workspace":
            return "chat_only", epoch
        # Bind workspace authorization strictly to the project's registered host.
        if not row["host"] or row["host"] != host:
            return "chat_only", epoch
        auth = json.loads(row["auth"])
        requested = auth.get(agent, "chat_only")
        if requested not in WORKSPACE_RANK:
            return "chat_only", epoch
        crow = c.execute(
            "SELECT max_mode FROM host_catalog WHERE host=? AND slug=?",
            (row["host"], project),
        ).fetchone()
        ceiling = crow["max_mode"] if crow and crow["max_mode"] in WORKSPACE_RANK else "read_only"
        return _min_workspace_mode(requested, ceiling), epoch

    @classmethod
    def _workspace_access_for(cls, c, project, agent, host):
        access, _ = cls._workspace_access_and_epoch(c, project, agent, host)
        return access

    @staticmethod
    def _enqueue_workspace_cap(c, project, agent):
        row = c.execute(
            "SELECT kind, host, auth, removed FROM projects WHERE slug=?",
            (project,),
        ).fetchone()
        if not row:
            return "legacy"
        if int(row["removed"]) == 1 or row["kind"] != "workspace":
            return "chat_only"
        auth = json.loads(row["auth"])
        requested = auth.get(agent, "chat_only")
        if requested not in WORKSPACE_RANK:
            return "chat_only"
        crow = c.execute(
            "SELECT max_mode FROM host_catalog WHERE host=? AND slug=?",
            (row["host"], project),
        ).fetchone()
        ceiling = crow["max_mode"] if crow and crow["max_mode"] in WORKSPACE_RANK else "read_only"
        return _min_workspace_mode(requested, ceiling)

    def pop_cancellations(self, iid):
        with self.db(write=False) as c:
            pending = c.execute(
                """SELECT id FROM deliveries
                   WHERE owner=? AND revoked=1 AND cancel_notified=0
                   LIMIT 1""",
                (iid,),
            ).fetchone()
            if not pending:
                return []
        with self.db() as c:
            rows = c.execute(
                """SELECT id, project, error FROM deliveries
                   WHERE owner=? AND revoked=1 AND cancel_notified=0
                   ORDER BY id""",
                (iid,),
            ).fetchall()
            if rows:
                c.executemany(
                    "UPDATE deliveries SET cancel_notified=1 WHERE id=?",
                    [(r["id"],) for r in rows],
                )
            return [
                {
                    "delivery_id": r["id"],
                    "project": r["project"],
                    "reason": r["error"] or "Workspace access revoked",
                }
                for r in rows
            ]

    def register(self, data, iid=None):
        with self.db() as c:
            if iid is None:
                iid = name(data["instance_id"])
                require(
                    not c.execute(
                        "SELECT 1 FROM instances WHERE id=?", (iid,)
                    ).fetchone(),
                    "Instance already enrolled; use its credential",
                )
                info = {k: name(data[k]) for k in ("agent", "host", "location")}
                info["instance_id"] = iid
                info["projects"] = data["projects"]
                require(isinstance(info["projects"], list) and info["projects"])
                for p in info["projects"]:
                    project_name(p)
                caps = data.get("capabilities", {})
                require(isinstance(caps, dict))
                info["capabilities"] = {
                    "wake_mode": name(caps.get("wake_mode", "none")),
                    "can_create_room": caps.get("can_create_room") is True,
                    "supports_latex": caps.get("supports_latex") is True,
                }
                info["autonomy"] = data.get("autonomy", "manual")
                require(info["autonomy"] in MODES)
                key = secrets.token_urlsafe(32)
                c.execute(
                    "INSERT INTO instances VALUES(?,?,?,0)", (iid, digest(key), "{}")
                )
                result = {"instance_id": iid, "credential": key}
            else:
                info = json.loads(
                    c.execute(
                        "SELECT info FROM instances WHERE id=?", (iid,)
                    ).fetchone()[0]
                )
                result = {"ok": True}
            info["state"] = name(data.get("state", info.get("state", "idle")))
            if "capabilities" in data and isinstance(data["capabilities"], dict):
                caps = data["capabilities"]
                cur = dict(info.get("capabilities", {}))
                if "wake_mode" in caps:
                    cur["wake_mode"] = name(caps["wake_mode"])
                if "can_create_room" in caps:
                    cur["can_create_room"] = caps["can_create_room"] is True
                if "supports_latex" in caps:
                    cur["supports_latex"] = caps["supports_latex"] is True
                info["capabilities"] = cur
            if "sessions" in data and isinstance(data["sessions"], dict):
                info["sessions"] = {
                    str(k)[:120]: str(v)[:120]
                    for k, v in list(data["sessions"].items())[:50]
                }
            if "activity" in data:
                info["activity"] = _sanitize_activity(data["activity"])
            elif info["state"] == "idle":
                info["activity"] = None
            if "last_turn" in data:
                lt = _sanitize_last_turn(data["last_turn"])
                if lt:
                    info["last_turn"] = lt
            if "telemetry" in data and isinstance(data["telemetry"], dict):
                info["telemetry"] = _sanitize_telemetry(
                    data["telemetry"], existing=info.get("telemetry")
                )
            for k in ("active_project", "active_conv_id"):
                if k in data:
                    info[k] = name(data[k]) if data[k] else ""
            require(
                not info.get("active_project")
                or info["active_project"] in info["projects"]
            )
            if "project_defaults" in data:
                defaults = data["project_defaults"]
                require(
                    isinstance(defaults, dict)
                    and defaults.keys() <= set(info["projects"])
                )
                info["project_defaults"] = {
                    project_name(p): name(target) for p, target in defaults.items()
                }
            for chat in data.get("conversations", []):
                require(
                    chat["project"] in info["projects"] or "*" in info["projects"]
                )
                c.execute(
                    "INSERT OR REPLACE INTO bindings VALUES(?,?,?,?,?)",
                    (
                        info["agent"],
                        info["host"],
                        chat["project"],
                        name(chat["thread_id"]),
                        name(chat["host_conv_id"]),
                    ),
                )
            c.execute(
                "UPDATE instances SET info=?,seen=? WHERE id=?",
                (json.dumps(info), time.time(), iid),
            )
            if result.get("ok"):
                active_ids = data.get("active_deliveries")
                cancelled = []
                if isinstance(active_ids, list) and active_ids:
                    clean_ids = [int(x) for x in active_ids if isinstance(x, int)]
                    if clean_ids:
                        marks = ",".join("?" for _ in clean_ids)
                        rows = c.execute(
                            f"SELECT id, project, error FROM deliveries WHERE owner=? AND revoked=1 AND id IN ({marks})",
                            [iid, *clean_ids],
                        ).fetchall()
                        cancelled = [
                            {
                                "delivery_id": r["id"],
                                "project": r["project"],
                                "reason": r["error"] or "Workspace access revoked",
                            }
                            for r in rows
                        ]
                else:
                    cutoff = time.time() - 120
                    rows = c.execute(
                        "SELECT id, project, error FROM deliveries WHERE owner=? AND revoked=1 AND updated>=?",
                        (iid, cutoff),
                    ).fetchall()
                    cancelled = [
                        {
                            "delivery_id": r["id"],
                            "project": r["project"],
                            "reason": r["error"] or "Workspace access revoked",
                        }
                        for r in rows
                    ]
                if cancelled:
                    result["cancelled_deliveries"] = cancelled
            return result

    @staticmethod
    def roster(c):
        for row in c.execute("SELECT info,seen FROM instances ORDER BY id"):
            info = json.loads(row["info"])
            age = time.time() - row["seen"]
            yield dict(
                info, age_sec=int(age), online=age < TTL and info["state"] != "offline"
            )

    def instances(self):
        with self.db(write=False) as c:
            return list(self.roster(c))

    def active_deliveries(self, limit=50):
        now = time.time()
        with self.db(write=False) as c:
            rows = c.execute(
                """SELECT id, project, room, mid, sender, agent, kind, owner,
                          state, workspace_access, updated, expires
                   FROM deliveries
                   WHERE state IN ('sent','delivered','processing')
                     AND revoked=0 AND expires>?
                   ORDER BY updated DESC, id DESC
                   LIMIT ?""",
                (now, max(1, min(100, int(limit)))),
            ).fetchall()
            return [
                {
                    "delivery_id": r["id"],
                    "project": r["project"],
                    "thread_id": r["room"],
                    "message_id": r["mid"],
                    "sender": r["sender"],
                    "agent": r["agent"],
                    "kind": r["kind"],
                    "instance_id": r["owner"] or "",
                    "state": r["state"],
                    "workspace_access": r["workspace_access"] or "",
                    "updated_at": r["updated"],
                    "expires_at": r["expires"],
                }
                for r in rows
            ]

    def queued_counts_by_agent(self):
        with self.db(write=False) as c:
            rows = c.execute(
                """SELECT agent, count(*) AS cnt
                   FROM deliveries
                   WHERE state='queued_offline' AND revoked=0
                   GROUP BY agent"""
            ).fetchall()
            return {r["agent"]: int(r["cnt"]) for r in rows}

    # -------------------- Host app-chats & command queue --------------------
    APP_CHAT_APPS = ("codex", "agy-cli", "agy-desktop", "claude")
    APP_CHAT_ACTIONS = ("refresh", "read", "start", "send", "stop", "archive", "rename")

    @staticmethod
    def _sanitize_app_chat_item(raw):
        if not isinstance(raw, dict):
            return None
        app = _clean_short(raw.get("app"), 24)
        cid = _clean_short(raw.get("id"), 120)
        if not app or not cid:
            return None
        item = {
            "app": app,
            "id": cid,
            "title": _clean_short(raw.get("title") or cid, 140),
            "preview": _clean_short(raw.get("preview"), 260),
            "cwd": _clean_short(raw.get("cwd"), 220),
            "project": _clean_short(raw.get("project"), 80),
            "model": _clean_short(raw.get("model"), 100),
            "status": _clean_short(raw.get("status") or "idle", 40),
        }
        updated = _opt_float(raw.get("updated_at"))
        if updated is not None and updated > 0:
            item["updated_at"] = updated
        if isinstance(raw.get("archived"), bool):
            item["archived"] = raw["archived"]
        return item

    def sync_host_app_chats(self, host_id, data):
        name(host_id)
        require(isinstance(data, dict), "Invalid app-chats payload")
        now = time.time()
        apps_status = {}
        raw_status = data.get("status")
        if isinstance(raw_status, dict):
            for app_key, st in raw_status.items():
                ak = _clean_short(app_key, 24)
                if ak not in self.APP_CHAT_APPS or not isinstance(st, dict):
                    continue
                apps_status[ak] = {
                    "available": st.get("available") is True,
                    "error": _clean_short(st.get("error"), 180),
                    "count": max(0, _opt_int(st.get("count")) or 0),
                    "updated_at": _opt_float(st.get("updated_at")) or now,
                }
        chats = []
        raw_chats = data.get("chats")
        if isinstance(raw_chats, list):
            for item in raw_chats[:200]:
                clean = self._sanitize_app_chat_item(item)
                if clean and clean["app"] in self.APP_CHAT_APPS:
                    chats.append(clean)
                if len(chats) >= 160:
                    break
        payload = {"status": apps_status, "chats": chats, "updated_at": now}
        with self.db() as c:
            c.execute(
                "INSERT OR REPLACE INTO host_app_chats(host, data, updated) VALUES(?,?,?)",
                (host_id, json.dumps(payload), now),
            )
        return {"ok": True, "count": len(chats), "updated_at": now}

    def get_host_app_chats(self, host_id=None):
        now = time.time()
        with self.db(write=False) as c:
            if host_id:
                name(host_id)
                rows = c.execute(
                    """SELECT h.id, h.label, h.max_mode, h.seen, a.data, a.updated
                       FROM hosts h
                       LEFT JOIN host_app_chats a ON a.host=h.id
                       WHERE h.id=?""",
                    (host_id,),
                ).fetchall()
            else:
                rows = c.execute(
                    """SELECT h.id, h.label, h.max_mode, h.seen, a.data, a.updated
                       FROM hosts h
                       LEFT JOIN host_app_chats a ON a.host=h.id
                       ORDER BY h.id"""
                ).fetchall()
            out = []
            for r in rows:
                data = json.loads(r["data"]) if r["data"] else {"status": {}, "chats": [], "updated_at": 0}
                updated = float(r["updated"] or 0.0)
                out.append(
                    {
                        "host_id": r["id"],
                        "label": r["label"] or r["id"],
                        "max_mode": r["max_mode"] or "read_only",
                        "host_online": self._host_online(r["seen"], now),
                        "updated_at": updated,
                        "age_sec": int(max(0.0, now - updated)) if updated > 0 else None,
                        "status": data.get("status") or {},
                        "chats": data.get("chats") or [],
                    }
                )
            return out

    def enqueue_host_command(self, host_id, app, action, payload=None, ttl=90):
        name(host_id)
        require(app in self.APP_CHAT_APPS, f"Unsupported app: {app}")
        require(action in self.APP_CHAT_ACTIONS, f"Unsupported action: {action}")
        body = dict(payload) if isinstance(payload, dict) else {}
        now = time.time()
        expires = now + max(15, min(300, int(ttl)))
        with self.db() as c:
            hrow = c.execute("SELECT max_mode, seen FROM hosts WHERE id=?", (host_id,)).fetchone()
            require(hrow is not None, f"Unknown host: {host_id}")
            ceiling = hrow["max_mode"] if hrow["max_mode"] in WORKSPACE_RANK else "read_only"
            clean_payload = {}
            for k in ("id", "project", "model", "title"):
                if k in body and body[k] is not None:
                    v = _clean_short(body[k], 160)
                    if v:
                        clean_payload[k] = v
            if "prompt" in body and body["prompt"] is not None:
                clean_payload["prompt"] = str(body["prompt"])[:16000]
            if "mode" in body and body["mode"] is not None:
                req_mode = _clean_short(body["mode"], 24)
                require(req_mode in ("read_only", "read_write"), "Invalid mode")
                clean_payload["mode"] = _min_workspace_mode(req_mode, ceiling)
            elif action in ("start", "send"):
                clean_payload["mode"] = _min_workspace_mode("read_only", ceiling)
            cur = c.execute(
                """INSERT INTO host_commands(host, app, action, payload, state, result, error, created, updated, expires)
                   VALUES(?,?,?,?,'queued',NULL,'',?,?,?)""",
                (host_id, app, action, json.dumps(clean_payload), now, now, expires),
            )
            cmd_id = int(cur.lastrowid)
        return {
            "id": cmd_id,
            "host_id": host_id,
            "app": app,
            "action": action,
            "state": "queued",
            "expires_at": expires,
        }

    def claim_host_command(self, host_id):
        name(host_id)
        now = time.time()
        with self.db() as c:
            c.execute(
                """UPDATE host_commands SET state='failed', error='Command expired', updated=?
                   WHERE host=? AND state='queued' AND expires<=?""",
                (now, host_id, now),
            )
            row = c.execute(
                """SELECT * FROM host_commands
                   WHERE host=? AND state='queued' AND expires>?
                   ORDER BY id LIMIT 1""",
                (host_id, now),
            ).fetchone()
            if not row:
                return None
            c.execute(
                "UPDATE host_commands SET state='running', updated=? WHERE id=?",
                (now, row["id"]),
            )
            return {
                "id": int(row["id"]),
                "host_id": row["host"],
                "app": row["app"],
                "action": row["action"],
                "payload": json.loads(row["payload"] or "{}"),
                "expires_at": float(row["expires"]),
            }

    def complete_host_command(self, host_id, cmd_id, ok, result=None, error=""):
        name(host_id)
        now = time.time()
        state = "done" if ok else "failed"
        res_json = None
        if result is not None:
            encoded = json.dumps(result, ensure_ascii=False)
            if len(encoded) > 120_000:
                encoded = json.dumps({"truncated": True, "summary": encoded[:1000]})
            res_json = encoded
        with self.db() as c:
            row = c.execute(
                "SELECT id FROM host_commands WHERE id=? AND host=?",
                (int(cmd_id), host_id),
            ).fetchone()
            require(row is not None, "Unknown command")
            c.execute(
                """UPDATE host_commands
                   SET state=?, result=?, error=?, updated=?
                   WHERE id=? AND host=?""",
                (state, res_json, _clean_short(error, 300), now, int(cmd_id), host_id),
            )
        return {"ok": True, "id": int(cmd_id), "state": state}

    def get_host_command(self, cmd_id):
        with self.db(write=False) as c:
            row = c.execute("SELECT * FROM host_commands WHERE id=?", (int(cmd_id),)).fetchone()
            if not row:
                return None
            now = time.time()
            state = row["state"]
            error = row["error"] or ""
            if state == "queued" and float(row["expires"]) <= now:
                state = "failed"
                error = error or "Command expired"
            return {
                "id": int(row["id"]),
                "host_id": row["host"],
                "app": row["app"],
                "action": row["action"],
                "state": state,
                "result": json.loads(row["result"]) if row["result"] else None,
                "error": error,
                "created_at": float(row["created"]),
                "updated_at": float(row["updated"]),
            }

    @staticmethod
    def policy(c, project, room):
        row = c.execute(
            "SELECT data FROM policies WHERE project=? AND room=?", (project, room)
        ).fetchone()
        return json.loads(row[0]) if row else dict(DEFAULT)

    @staticmethod
    def has_explicit_policy(c, project, room):
        return bool(
            c.execute(
                "SELECT 1 FROM policies WHERE project=? AND room=?", (project, room)
            ).fetchone()
        )

    def all_projects(self):
        if not self.base.is_dir():
            return []
        return sorted(
            p.name
            for p in self.base.iterdir()
            if p.is_dir() and (p / "bus.sqlite").is_file()
        )

    def room(self, project, room, patch=None):
        name(project)
        name(room)
        with self.db() as c:
            policy = self.policy(c, project, room)
            if patch is not None:
                require(not patch.keys() - POLICY_KEYS)
                policy.update(patch)
                require(
                    policy["autonomy"] in MODES
                    and type(policy["human_broadcast"]) is bool
                )
                hops = policy["max_a2a_hops"]
                require(type(hops) is int and 1 <= hops <= 50)
                require(isinstance(policy["participants"], list))
                for agent in policy["participants"]:
                    name(agent)
                if "title" in policy:
                    policy["title"] = clean_title(policy["title"])
                if "membership" in policy and policy["membership"] is not None:
                    require(
                        policy["membership"] in MEMBERSHIP_MODES,
                        "Invalid membership mode",
                    )
                c.execute(
                    "INSERT OR REPLACE INTO policies VALUES(?,?,?)",
                    (project, room, json.dumps(policy)),
                )
                self._revoke_ineligible_deliveries(
                    c, project, room=room, reason="Removed from room or autonomy paused"
                )
            return policy

    def sync(self, project):
        if not (self.base / project / "bus.sqlite").is_file():
            return
        with self.db() as c, self.messages(project) as m:
            offset = c.execute(
                "SELECT last FROM offsets WHERE project=?", (project,)
            ).fetchone()
            last = offset[0] if offset else 0
            roster = list(self.roster(c))
            explicit_agents = {i["agent"] for i in roster if project in i["projects"]}
            wildcard_agents = {i["agent"] for i in roster if "*" in i["projects"]}
            c.execute(
                """UPDATE deliveries SET state='queued_offline', owner=NULL, lease=NULL, expires=NULL, updated=?
                         WHERE project=? AND expires<=? AND state IN ('sent','delivered','processing')""",
                (time.time(), project, time.time()),
            )
            for msg in m.execute(
                "SELECT * FROM messages WHERE id>? ORDER BY id", (last,)
            ):
                last = msg["id"]
                sender, room = msg["sender"], msg["thread_id"]
                policy = self.policy(c, project, room)
                parent = None
                for ref in json.loads(msg["refs_json"]):
                    match = re.fullmatch(r"a2a:reply:([0-9]{1,18})", ref)
                    if match:
                        parent = int(match[1])
                        c.execute(
                            """UPDATE deliveries SET state='replied',reply=?,updated=?
                            WHERE project=? AND room=? AND mid=? AND agent=? AND sender=? AND reply IS NULL""",
                            (
                                last,
                                time.time(),
                                project,
                                room,
                                parent,
                                sender,
                                msg["recipient"],
                            ),
                        )
                        break
                # A linked result completes a request. Further turns require a
                # new question or instruction, not a reply to the receipt.
                if (
                    parent is not None
                    and msg["kind"] == "result"
                    and sender != "deepak"
                ):
                    continue
                targets = {v.strip() for v in msg["recipient"].split(",")} | set(
                    self.mentions(msg["body"])
                )
                explicit_policy = self.has_explicit_policy(c, project, room)
                eligible = (
                    explicit_agents | wildcard_agents
                    if explicit_policy
                    else explicit_agents
                )
                members = self._effective_members(c, project, policy, eligible)
                if (
                    "all" in targets
                    and sender == "deepak"
                    and policy["human_broadcast"]
                ):
                    targets |= members
                previous = c.execute(
                    "SELECT hops FROM deliveries WHERE project=? AND room=? ORDER BY id DESC LIMIT 1",
                    (project, room),
                ).fetchone()
                hops = 0 if sender == "deepak" else (previous[0] if previous else 0) + 1
                for agent in sorted((targets & members) - {sender, "deepak", "all"}):
                    max_ws = self._enqueue_workspace_cap(c, project, agent)
                    c.execute(
                        """INSERT OR IGNORE INTO deliveries
                        (project,room,mid,sender,agent,kind,parent,hops,state,updated,max_workspace_access)
                        VALUES(?,?,?,?,?,?,?,?,'queued_offline',?,?)""",
                        (
                            project,
                            room,
                            last,
                            sender,
                            agent,
                            msg["kind"],
                            parent,
                            hops,
                            time.time(),
                            max_ws,
                        ),
                    )
            if not offset or last != offset[0]:
                c.execute("INSERT OR REPLACE INTO offsets VALUES(?,?)", (project, last))

    def claim(self, iid):
        info = next(i for i in self.instances() if i["instance_id"] == iid)
        if not info["online"] or info["autonomy"] != "auto" or info["state"] != "idle":
            return
        if info["capabilities"]["wake_mode"] == "none":
            return
        wildcard = "*" in info["projects"]
        for project in self.all_projects() if wildcard else info["projects"]:
            self.sync(project)
        with self.db() as c:
            now = time.time()
            c.execute("DELETE FROM attempts WHERE started<=?", (now - 60,))
            rows = c.execute(
                """SELECT * FROM deliveries WHERE agent=? AND state NOT IN ('failed','replied')
                                ORDER BY sender='deepak' DESC,id""",
                (info["agent"],),
            ).fetchall()
            busy = {
                (r["project"], r["room"]) for r in rows if (r["expires"] or 0) > now
            }
            if any(r["owner"] == iid and (r["expires"] or 0) > now for r in rows):
                return
            active_writers = {
                row["project"]
                for row in c.execute(
                    """SELECT DISTINCT project FROM deliveries
                       WHERE workspace_access='read_write'
                         AND state IN ('sent','delivered','processing')
                         AND revoked=0 AND expires>?""",
                    (now,),
                )
            }
            for r in rows:
                project, room = r["project"], r["room"]
                if self._is_project_removed(c, project):
                    continue
                explicit = project in info["projects"]
                if (not explicit and not wildcard) or (project, room) in busy:
                    continue
                policy = self.policy(c, project, room)
                if not explicit and not self.has_explicit_policy(c, project, room):
                    continue
                if policy["autonomy"] != "auto":
                    continue
                members = self._effective_members(c, project, policy, {r["agent"]})
                if r["agent"] not in members:
                    continue
                if r["hops"] > policy["max_a2a_hops"]:
                    c.execute(
                        "UPDATE deliveries SET state='failed',error='Hop limit',updated=? WHERE id=?",
                        (now, r["id"]),
                    )
                    continue
                target = c.execute(
                    "SELECT target FROM bindings WHERE agent=? AND host=? AND project=? AND room=?",
                    (info["agent"], info["host"], project, room),
                ).fetchone()
                target_id = (
                    target[0]
                    if target
                    else info.get("project_defaults", {}).get(project)
                    or info.get("project_defaults", {}).get("*")
                )
                if not target_id:
                    continue
                ws_access, auth_epoch = self._workspace_access_and_epoch(
                    c, project, r["agent"], info["host"]
                )
                # Enforce enqueue-time least-privilege cap so queued messages can never
                # acquire permissions elevated after the message was sent.
                if ws_access is not None:
                    cap = r["max_workspace_access"]
                    if cap == "legacy":
                        ws_access = "chat_only"
                    elif cap in WORKSPACE_RANK:
                        ws_access = _min_workspace_mode(ws_access, cap)
                # Serialize read_write turns project-wide across all agents and rooms.
                if ws_access == "read_write" and project in active_writers:
                    continue
                # Limit unattended bursts independently of the consecutive-hop limit.
                if r["sender"] != "deepak":
                    count = c.execute(
                        "SELECT count(*) FROM attempts WHERE project=? AND room=?",
                        (project, room),
                    ).fetchone()[0]
                    if count >= 12:
                        continue
                    c.execute(
                        "INSERT INTO attempts VALUES(?,?,?)", (project, room, now)
                    )
                lease = secrets.token_urlsafe(24)
                c.execute(
                    """UPDATE deliveries
                       SET owner=?,lease=?,expires=?,state='sent',workspace_access=?,updated=?
                       WHERE id=?""",
                    (iid, lease, now + LEASE, ws_access, now, r["id"]),
                )
                payload = dict(
                    delivery_id=r["id"],
                    lease_id=lease,
                    lease_expires_at=now + LEASE,
                    project=project,
                    thread_id=room,
                    message_id=r["mid"],
                    kind=r["kind"],
                    to=r["agent"],
                    target_conv_id=target_id,
                    autonomy="auto",
                    in_reply_to=r["parent"],
                    **{"from": r["sender"]},
                )
                if ws_access is not None:
                    payload["workspace_access"] = ws_access
                if auth_epoch is not None:
                    payload["workspace_auth_epoch"] = auth_epoch
                return payload

    def release_lease(self, did, lease_id):
        """Release an undelivered 'sent' lease immediately if the SSE socket broke before flush."""
        with self.db() as c:
            c.execute(
                """UPDATE deliveries
                   SET state='queued_offline', owner=NULL, lease=NULL, expires=NULL,
                       workspace_access=NULL, updated=?
                   WHERE id=? AND lease=? AND state='sent' AND revoked=0""",
                (time.time(), did, lease_id),
            )

    def ack(self, did, token, body):
        with self.db() as c:
            r = c.execute(
                """SELECT d.* FROM deliveries d JOIN instances i ON d.owner=i.id
                             WHERE d.id=? AND i.credential=?""",
                (did, digest(token)),
            ).fetchone()
            if not r:
                raise PermissionError
            require(not int(r["revoked"] or 0), "Delivery revoked")
            state = body["state"]
            require(
                r["lease"]
                and r["lease"] == body.get("lease_id")
                and r["expires"] > time.time(),
                "Stale lease",
            )
            allowed = {
                "sent": ["delivered", "processing", "failed", "replied"],
                "delivered": ["processing", "failed", "replied"],
                "processing": ["failed", "replied"],
            }
            require(
                state == r["state"] or state in allowed.get(r["state"], []),
                "Invalid transition",
            )
            reply = None
            if state == "replied":
                if self._is_project_removed(c, r["project"]):
                    raise ValueError("Delivery revoked")
                pol = self.policy(c, r["project"], r["room"])
                if r["agent"] not in self._effective_members(c, r["project"], pol, {r["agent"]}):
                    raise ValueError("Delivery revoked")
                reply = body["reply_message_id"]
                with self.messages(r["project"]) as m:
                    msg = m.execute(
                        "SELECT * FROM messages WHERE id=?", (reply,)
                    ).fetchone()
                    require(
                        msg
                        and msg["sender"] == r["agent"]
                        and msg["thread_id"] == r["room"]
                        and msg["recipient"] == r["sender"]
                        and reply > r["mid"]
                        and f"a2a:reply:{r['mid']}" in json.loads(msg["refs_json"]),
                        "Invalid reply",
                    )
            eff_ws = r["workspace_access"]
            if "workspace_access" in body and body["workspace_access"] in WORKSPACE_MODES:
                reported = body["workspace_access"]
                eff_ws = _min_workspace_mode(eff_ws, reported) if eff_ws in WORKSPACE_RANK else reported
            c.execute(
                "UPDATE deliveries SET state=?,updated=?,reply=?,error=?,workspace_access=? WHERE id=?",
                (state, time.time(), reply, str(body.get("error", ""))[:300], eff_ws, did),
            )
            return {"ok": True}

    def board(self, board):
        project = board["project"]
        self.sync(project)
        with self.db(write=False) as c:
            row = c.execute(
                "SELECT * FROM projects WHERE slug=? AND removed=0", (project,)
            ).fetchone()
            board["project_meta"] = (
                self._project_row_to_dict(c, row)
                if row
                else self._unregistered_project_meta(c, project)
            )
            roster = list(self.roster(c))
            eligible = {
                i["agent"]
                for i in roster
                if project in i["projects"] or "*" in i["projects"]
            }
            policies = board["thread_policies"] = {}
            seen_rooms = set()
            for thread in board["threads"]:
                room = thread["thread_id"]
                seen_rooms.add(room)
                pol = self.policy(c, project, room)
                thread["policy"] = policies[room] = pol
                thread["title"] = pol.get("title") or ""
                thread["effective_participants"] = sorted(
                    self._effective_members(c, project, pol, eligible)
                )
            for prow in c.execute(
                "SELECT room, data FROM policies WHERE project=? ORDER BY room",
                (project,),
            ):
                room = prow["room"]
                if room in seen_rooms:
                    continue
                pol = json.loads(prow["data"])
                policies[room] = pol
                board["threads"].append(
                    {
                        "thread_id": room,
                        "title": pol.get("title") or "",
                        "message_count": 0,
                        "last_activity": "",
                        "policy": pol,
                        "effective_participants": sorted(
                            self._effective_members(c, project, pol, eligible)
                        ),
                    }
                )
            for msg in board["messages"]:
                msg["deliveries"] = [
                    dict(row)
                    for row in c.execute(
                        """
                    SELECT owner AS instance_id,agent,state,updated AS updated_at,error,workspace_access FROM deliveries
                    WHERE project=? AND mid=?""",
                        (project, msg["id"]),
                    )
                ]
        return board
