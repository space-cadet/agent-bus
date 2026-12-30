"""Regression test for SQLite 3.51.0 WAL connect/close concurrency deadlock."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from agent_hub.server.store import HubStore


def test_store_concurrent_read_and_write_no_deadlock(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "hub.sqlite")
    errors: list[BaseException] = []
    counts = {"writes": 0, "reads": 0}
    lock = threading.Lock()

    def writer() -> None:
        try:
            for i in range(150):
                now = time.time()
                with store.write_tx() as conn:
                    conn.execute(
                        """INSERT INTO agents
                           (agent_id, kind, display_name, description, capabilities_json,
                            is_cloud, active, created_at, updated_at)
                           VALUES ('worker-test', 'agent', ?, '', '{}', 0, 1, ?, ?)
                           ON CONFLICT(agent_id) DO UPDATE SET
                             display_name = excluded.display_name,
                             updated_at = excluded.updated_at""",
                        (f"iter-{i}", now, now),
                    )
                with lock:
                    counts["writes"] += 1
        except BaseException as exc:  # pragma: no cover - captured for assertion
            errors.append(exc)

    def reader() -> None:
        try:
            for _ in range(150):
                with store.read_conn() as conn:
                    conn.execute("SELECT count(*) FROM agents").fetchone()
                with lock:
                    counts["reads"] += 1
        except BaseException as exc:  # pragma: no cover - captured for assertion
            errors.append(exc)

    threads = [
        threading.Thread(target=writer, daemon=True),
        threading.Thread(target=reader, daemon=True),
        threading.Thread(target=reader, daemon=True),
        threading.Thread(target=reader, daemon=True),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)
        assert not t.is_alive(), "Deadlock detected in concurrent HubStore read_conn/write_tx"

    assert not errors, f"Unexpected errors: {errors}"
    assert counts["writes"] == 150
    assert counts["reads"] == 450
