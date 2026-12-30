"""Tests for lossless, idempotent migration from v2 (~/.agent-bus) to v3 hub.sqlite."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from fastapi.testclient import TestClient

from agent_hub.server.api import create_app
from agent_hub.server.auth import sha256_hex
from agent_hub.server.config import ServerConfig
from agent_hub.server.migrate_v2 import migrate_v2


def _build_fake_v2(src: Path) -> dict[str, str]:
    src.mkdir(parents=True, exist_ok=True)
    admin_tok = "v2-admin-secret-token"
    dev_tok = "v2-android-device-token"
    neon_tok = "v2-neon-agent-token"
    host_tok = "v2-host-token"
    worker_tok = "v2-worker-token"

    (src / "auth.json").write_text(json.dumps({"token": admin_tok, "created_at": "2026-12-20T10:00:00+05:30"}))
    (src / "devices.json").write_text(
        json.dumps([{"id": "pixel-8", "name": "Phone", "platform": "android", "version": "1.3", "created_at": "2026-12-21T10:00:00+05:30", "last_seen_at": "2026-12-25T10:00:00+05:30", "key_hash": sha256_hex(dev_tok)}])
    )
    (src / "agent-tokens.json").write_text(
        json.dumps([{"id": "tok1", "agent": "neon", "name": "neon", "created_at": "2026-12-22T10:00:00+05:30", "key_hash": sha256_hex(neon_tok)}])
    )
    (src / "agents.json").write_text(json.dumps({"neon": {"last_seen_at": "2026-12-29T10:00:00+05:30"}, "dot": {"last_seen_at": "2026-12-29T11:00:00+05:30"}}))

    now = time.time()
    rconn = sqlite3.connect(src / "routing.sqlite")
    rconn.executescript(
        """
        CREATE TABLE hosts(id TEXT PRIMARY KEY, label TEXT, credential TEXT, max_mode TEXT, seen REAL);
        CREATE TABLE host_catalog(host TEXT, slug TEXT, name TEXT, root_label TEXT, indicators TEXT, available INTEGER, max_mode TEXT, updated REAL, PRIMARY KEY(host,slug));
        CREATE TABLE projects(slug TEXT PRIMARY KEY, title TEXT, host TEXT, kind TEXT, archived INTEGER, team TEXT, auth TEXT, created REAL, updated REAL, removed INTEGER DEFAULT 0, auth_epoch INTEGER DEFAULT 1);
        CREATE TABLE policies(project TEXT, room TEXT, data TEXT, PRIMARY KEY(project,room));
        CREATE TABLE instances(id TEXT PRIMARY KEY, credential TEXT, info TEXT, seen REAL);
        CREATE TABLE deliveries(id INTEGER PRIMARY KEY, project TEXT, room TEXT, mid INTEGER, sender TEXT, agent TEXT, kind TEXT, parent INTEGER, hops INTEGER, state TEXT, owner TEXT, lease TEXT, expires REAL, updated REAL, error TEXT, reply INTEGER, max_workspace_access TEXT, workspace_access TEXT, revoked INTEGER DEFAULT 0, cancel_notified INTEGER DEFAULT 0);
        CREATE TABLE host_app_chats(host TEXT PRIMARY KEY, data TEXT, updated REAL);
        """
    )
    rconn.execute("INSERT INTO hosts VALUES('deepak-mac','Mac',?,'read_write',?)", (sha256_hex(host_tok), now))
    rconn.execute("INSERT INTO host_catalog VALUES('deepak-mac','demo','Demo Repo','code','{\"git\":true}',1,'read_write',?)", (now,))
    rconn.execute("INSERT INTO projects VALUES('demo','Demo Repo','deepak-mac','workspace',0,'[\"neon\"]','{\"neon\":\"read_only\"}',?,?,0,3)", (now - 100, now))
    rconn.execute("INSERT INTO policies VALUES('demo','room1','{\"title\":\"Room One\",\"membership\":\"inherit\",\"autonomy\":\"auto\"}')")
    rconn.execute("INSERT INTO policies VALUES('demo','empty-room','{\"title\":\"Empty Room\",\"membership\":\"custom\",\"participants\":[\"codex\"],\"autonomy\":\"auto\"}')")
    rconn.execute(
        "INSERT INTO instances VALUES('neon@mac:room1',?,?,?)",
        (
            sha256_hex(worker_tok),
            json.dumps(
                {
                    "agent": "neon",
                    "host": "deepak-mac",
                    "location": "room1",
                    "projects": ["*"],
                    "state": "idle",
                    "last_turn": {"project": "demo", "thread_id": "room1", "model": "gemini-2.5-pro", "status": "ok", "duration_sec": 4.2},
                }
            ),
            now,
        ),
    )
    rconn.execute(
        "INSERT INTO deliveries VALUES(1,'demo','room1',2,'deepak','neon','handoff',NULL,0,'queued_offline',NULL,NULL,0,?,'',NULL,'read_only',NULL,0,0)",
        (now,),
    )
    rconn.execute(
        "INSERT INTO host_app_chats VALUES('deepak-mac',?,?)",
        (
            json.dumps(
                {
                    "status": {"codex": {"available": True, "error": "", "count": 1}},
                    "chats": [{"app": "codex", "id": "c1", "title": "Codex Chat", "updated_at": now}],
                }
            ),
            now,
        ),
    )
    rconn.commit()
    rconn.close()

    proj_dir = src / "demo"
    proj_dir.mkdir()
    bconn = sqlite3.connect(proj_dir / "bus.sqlite")
    bconn.executescript(
        """
        CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, thread_id TEXT, sender TEXT, recipient TEXT, kind TEXT, subject TEXT, body TEXT, refs_json TEXT);
        CREATE TABLE cursors(agent TEXT PRIMARY KEY, last_read_id INTEGER, updated_at TEXT);
        CREATE TABLE locks(resource TEXT PRIMARY KEY, owner TEXT, reason TEXT, acquired_at TEXT, expires_at REAL);
        """
    )
    bconn.execute("INSERT INTO messages VALUES(1,'2026-12-25T10:00:00+05:30','room1','antigravity','deepak','note','Hi','First msg','[]')")
    bconn.execute("INSERT INTO messages VALUES(2,'2026-12-25T10:05:00+05:30','room1','deepak','gemini','handoff','Go','Follow up','[\"a2a:reply:1\"]')")
    bconn.execute("INSERT INTO cursors VALUES('neon',1,'2026-12-25T10:01:00+05:30')")
    bconn.execute("INSERT INTO locks VALUES('main.py','neon','editing','2026-12-25T10:00:00+05:30',?)", (now + 3600,))
    bconn.commit()
    bconn.close()

    return {"admin": admin_tok, "device": dev_tok, "neon": neon_tok, "host": host_tok, "worker": worker_tok}


def test_migrate_v2_dry_run_idempotent_and_token_compat(tmp_path: Path) -> None:
    src = tmp_path / "v2"
    dst = tmp_path / "v3"
    toks = _build_fake_v2(src)

    # Dry-run leaves target directory absent
    dry = migrate_v2(src, dst, dry_run=True)
    assert dry["dry_run"] is True
    assert dry["messages"] == 2
    assert dry["queued_jobs"] == 1
    assert not (dst / "hub.sqlite").exists()

    # Real run imports everything losslessly
    run1 = migrate_v2(src, dst, dry_run=False)
    assert run1["messages"] == 2
    assert run1["devices"] == 1
    assert run1["agent_tokens"] == 1
    assert run1["queued_jobs"] == 1
    assert run1["locks"] == 1

    # Second run is completely idempotent (0 duplicate inserts)
    run2 = migrate_v2(src, dst, dry_run=False)
    assert run2["messages"] == 0
    assert run2["chats"] == 0
    assert run2["read_cursors"] == 0
    assert run2["devices"] == 0
    assert run2["agent_tokens"] == 0
    assert run2["queued_jobs"] == 0
    assert run2["locks"] == 0

    # All migrated SHA-256 tokens work drop-in on the v3 FastAPI server
    cfg = ServerConfig.from_env(base_dir=dst)
    app = create_app(cfg)
    with TestClient(app) as c:
        adm_h = {"Authorization": f"Bearer {toks['admin']}"}
        for role_key, expected_role in (("admin", "admin"), ("device", "device"), ("neon", "agent"), ("host", "host"), ("worker", "worker")):
            me = c.get("/api/v2/auth/me", headers={"Authorization": f"Bearer {toks[role_key]}"})
            assert me.status_code == 200
            assert me.json()["principal"]["role"] == expected_role

        chats = c.get("/api/v2/chats", headers=adm_h).json()["chats"]
        assert len(chats) == 2
        by_slug = {ch["slug"]: ch for ch in chats}
        assert "empty-room" in by_slug
        assert by_slug["empty-room"]["effective_members"] == ["codex"]

        cid = by_slug["room1"]["chat_id"]
        msgs = c.get(f"/api/v2/chats/{cid}/messages", headers=adm_h).json()["messages"]
        assert [m["seq"] for m in msgs] == [1, 2]
        assert msgs[0]["sender_id"] == "neon"
        assert msgs[0]["meta"]["legacy_sender"] == "antigravity"
        assert msgs[1]["reply_to_message_id"] == msgs[0]["message_id"]

        # Migrated flat host_app_chats normalized into v3 apps and surfaced in compat /api/app-chats
        v2_apps = c.get("/api/v2/host/app-chats", headers=adm_h).json()["hosts"][0]["data"]
        assert v2_apps["apps"]["codex"][0]["id"] == "c1"
        assert v2_apps["status"]["codex"]["available"] is True
        v1_apps = c.get("/api/app-chats", headers=adm_h).json()["hosts"][0]
        assert v1_apps["chats"][0]["id"] == "c1"

        # Migrated worker last_turn and owner self-sent read cursor reflected in /api/overview
        ov = c.get("/api/overview", headers=adm_h).json()
        assert ov["counts"]["unread"] == 0
        inst = next(i for i in ov["instances"] if i["instance_id"] == "neon@mac:room1")
        assert inst["last_turn"]["status"] == "ok"
        assert inst["last_turn"]["project"] == "demo"
