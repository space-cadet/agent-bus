"""Tests for monotonic ULIDs, HubStore WAL/foreign_keys, migrations, backup, and Markdown export."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from agent_hub.server.store import HubStore
from agent_hub.ulid import is_valid_ulid, new_ulid, ulid_from_timestamp_and_seed


def test_ulid_monotonic_and_deterministic() -> None:
    vals = [new_ulid() for _ in range(50)]
    assert all(is_valid_ulid(v) for v in vals)
    assert vals == sorted(vals)
    assert len(set(vals)) == 50

    d1 = ulid_from_timestamp_and_seed(1700000000000, "v2:msg:demo:1")
    d2 = ulid_from_timestamp_and_seed(1700000000000, "v2:msg:demo:1")
    d3 = ulid_from_timestamp_and_seed(1700000001000, "v2:msg:demo:1")
    assert d1 == d2
    assert is_valid_ulid(d1)
    assert d1 < d3


def test_store_migrations_wal_fk_and_backup(tmp_path: Path) -> None:
    db_path = tmp_path / "hub.sqlite"
    store = HubStore(db_path)
    assert store.applied_migrations() == ["0001_initial"]
    # Running migrate again is idempotent
    assert store.migrate() == []

    with store.read_conn() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        actors = {r["agent_id"] for r in conn.execute("SELECT agent_id FROM agents").fetchall()}
        assert {"deepak", "system"} <= actors

    # Foreign key enforcement rejects orphan chat_members rows
    with store.write_tx() as conn:
        try:
            conn.execute(
                "INSERT INTO chat_members(chat_id, agent_id, is_member, session_epoch, updated_at) VALUES('missing', 'deepak', 1, 0, 1.0)"
            )
            raise AssertionError("Expected IntegrityError for invalid foreign key")
        except sqlite3.IntegrityError:
            pass

    bak_path = tmp_path / "backups" / "hub-backup.sqlite"
    out = store.backup(bak_path)
    assert out.is_file()
    bak_store = HubStore(out)
    assert bak_store.applied_migrations() == ["0001_initial"]


def test_export_chat_markdown(hub) -> None:
    c = hub["client"]
    h = hub["admin_headers"]
    chat = c.post("/api/v2/chats", json={"title": "Export Test", "membership_mode": "custom", "participants": ["neon"]}, headers=h).json()["chat"]
    c.post(f"/api/v2/chats/{chat['chat_id']}/messages", json={"to": ["neon"], "body": "Hello **Neon**"}, headers=h)
    resp = c.get(f"/api/v2/chats/{chat['chat_id']}/export", headers=h)
    assert resp.status_code == 200
    assert "# Export Test" in resp.text
    assert "Hello **Neon**" in resp.text
