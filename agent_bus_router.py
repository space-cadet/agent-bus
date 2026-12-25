"""Server-owned routing. Project databases remain the durable message log."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager

DEFAULT = {
    "autonomy": "auto",
    "participants": [],
    "human_broadcast": True,
    "max_a2a_hops": 6,
}
MODES = ("auto", "ask", "manual")
TTL = 90
LEASE = 120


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


class Router:
    def __init__(self, base, projects, mentions):
        self.base, self.mentions = base, mentions
        base.mkdir(parents=True, exist_ok=True)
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
                error TEXT, reply INTEGER, UNIQUE(project,mid,agent));
            CREATE TABLE IF NOT EXISTS attempts(project TEXT, room TEXT, started REAL);
            CREATE INDEX IF NOT EXISTS rate ON attempts(project,room,started);
            CREATE INDEX IF NOT EXISTS queue ON deliveries(agent,state,id);
            """)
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
    def db(self):
        with closing(sqlite3.connect(self.base / "routing.sqlite", timeout=10)) as c, c:
            c.row_factory = sqlite3.Row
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
        with self.db() as c:
            row = c.execute(
                "SELECT credential FROM instances WHERE id=?", (iid,)
            ).fetchone()
            return bool(row and hmac.compare_digest(row[0], digest(token)))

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
        with self.db() as c:
            return list(self.roster(c))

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
                require(not patch.keys() - DEFAULT.keys())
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
                c.execute(
                    "INSERT OR REPLACE INTO policies VALUES(?,?,?)",
                    (project, room, json.dumps(policy)),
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
                members = set(policy["participants"]) or (
                    explicit_agents | wildcard_agents
                    if explicit_policy
                    else explicit_agents
                )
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
                    c.execute(
                        """INSERT OR IGNORE INTO deliveries
                        (project,room,mid,sender,agent,kind,parent,hops,state,updated)
                        VALUES(?,?,?,?,?,?,?,?,'queued_offline',?)""",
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
            for r in rows:
                project, room = r["project"], r["room"]
                explicit = project in info["projects"]
                if (not explicit and not wildcard) or (project, room) in busy:
                    continue
                policy = self.policy(c, project, room)
                if not explicit and not self.has_explicit_policy(c, project, room):
                    continue
                if policy["autonomy"] != "auto" or (
                    policy["participants"] and r["agent"] not in policy["participants"]
                ):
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
                    "UPDATE deliveries SET owner=?,lease=?,expires=?,state='sent',updated=? WHERE id=?",
                    (iid, lease, now + LEASE, now, r["id"]),
                )
                return dict(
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

    def ack(self, did, token, body):
        with self.db() as c:
            r = c.execute(
                """SELECT d.* FROM deliveries d JOIN instances i ON d.owner=i.id
                             WHERE d.id=? AND i.credential=?""",
                (did, digest(token)),
            ).fetchone()
            if not r:
                raise PermissionError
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
            c.execute(
                "UPDATE deliveries SET state=?,updated=?,reply=?,error=? WHERE id=?",
                (state, time.time(), reply, str(body.get("error", ""))[:300], did),
            )
            return {"ok": True}

    def board(self, board):
        project = board["project"]
        self.sync(project)
        with self.db() as c:
            policies = board["thread_policies"] = {}
            for thread in board["threads"]:
                room = thread["thread_id"]
                thread["policy"] = policies[room] = self.policy(c, project, room)
            for msg in board["messages"]:
                msg["deliveries"] = [
                    dict(row)
                    for row in c.execute(
                        """
                    SELECT owner AS instance_id,agent,state,updated AS updated_at,error FROM deliveries
                    WHERE project=? AND mid=?""",
                        (project, msg["id"]),
                    )
                ]
        return board
