"""Shared pytest fixtures for Agent Hub v3 tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent_hub.server.api import create_app
from agent_hub.server.config import ServerConfig


@pytest.fixture()
def hub(tmp_path: Path):
    cfg = ServerConfig(
        base_dir=tmp_path / "hub",
        db_path=tmp_path / "hub" / "hub.sqlite",
        public_url="https://example.test/agent-hub",
        cookie_secure=False,
        queue_ttl_sec=3600,
        lease_ttl_sec=90,
        chat_read_timeout_sec=600,
        read_write_timeout_sec=1800,
        worker_online_ttl_sec=90,
        host_online_ttl_sec=180,
        sweeper_interval_sec=60.0,
    )
    app = create_app(cfg)
    svc = app.state.services
    admin_token = svc.auth.ensure_admin_token()
    assert admin_token is not None

    # Seed canonical agents used across tests
    for aid, name, is_cloud in (
        ("neon", "Neon", False),
        ("codex", "Codex", False),
        ("claude", "Claude", False),
        ("dot", "Dot", True),
    ):
        svc.directory.upsert_agent(agent_id=aid, display_name=name, is_cloud=is_cloud)
    svc.directory.add_alias("gemini", "neon")
    svc.directory.add_alias("emmy", "dot")

    agent_tokens = {}
    for aid in ("neon", "codex", "claude", "dot"):
        _, raw = svc.auth.create_credential(role="agent", agent_id=aid, display_name=aid)
        agent_tokens[aid] = raw

    with TestClient(app) as client:
        yield {
            "client": client,
            "app": app,
            "svc": svc,
            "cfg": cfg,
            "admin_token": admin_token,
            "agent_tokens": agent_tokens,
            "admin_headers": {"Authorization": f"Bearer {admin_token}"},
        }


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
