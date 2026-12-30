"""Shared pytest fixtures for Agent Hub v3 tests."""

from __future__ import annotations

from pathlib import Path
import socket
import threading
import time

import pytest
import uvicorn
from fastapi.testclient import TestClient

from agent_hub.server.api import create_app
from agent_hub.server.config import ServerConfig


def _make_test_config(tmp_path: Path) -> ServerConfig:
    return ServerConfig(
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


def _seed_hub(app):
    svc = app.state.services
    admin_token = svc.auth.ensure_admin_token()
    assert admin_token is not None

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
    return svc, admin_token, agent_tokens


@pytest.fixture()
def hub(tmp_path: Path):
    cfg = _make_test_config(tmp_path)
    app = create_app(cfg)
    svc, admin_token, agent_tokens = _seed_hub(app)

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


@pytest.fixture()
def live_hub(tmp_path: Path):
    """Run FastAPI control plane on an ephemeral 127.0.0.1 port for real HTTP/SSE clients."""
    cfg = _make_test_config(tmp_path)
    app = create_app(cfg)
    svc, admin_token, agent_tokens = _seed_hub(app)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.listen(64)

    uvi_cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(uvi_cfg)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()

    deadline = time.monotonic() + 10.0
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started, "uvicorn live_hub failed to start"

    try:
        yield {
            "base_url": f"http://127.0.0.1:{port}",
            "app": app,
            "svc": svc,
            "cfg": cfg,
            "admin_token": admin_token,
            "agent_tokens": agent_tokens,
            "admin_headers": {"Authorization": f"Bearer {admin_token}"},
        }
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
        sock.close()


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
