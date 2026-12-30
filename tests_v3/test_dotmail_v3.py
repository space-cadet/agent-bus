"""Tests for Dotmail v3 notifier cooldown, room-aware filtering, and strict chat_only client."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from agent_hub.clients.http import HubClient
from agent_hub.drivers.dotmail import (
    MIN_INTERVAL,
    DotmailClient,
    DotmailNotifier,
    cooldown_telemetry_item,
    maybe_send,
)


def test_dotmail_cooldown_reserved_before_smtp(tmp_path: Path) -> None:
    state = tmp_path / "wake-state.json"
    sent: list[bytes] = []

    # Failed submission still reserves the 31m cooldown to prevent mail storms
    with pytest.raises(RuntimeError):
        maybe_send(
            state,
            ["job-1"],
            "sender@example.com",
            "recipient@example.com",
            lambda _b: (_ for _ in ()).throw(RuntimeError("smtp down")),
            now=1000.0,
        )
    assert maybe_send(state, ["job-2"], "sender@example.com", "recipient@example.com", sent.append, now=1000.0 + 60.0) is False
    assert sent == []

    cd = cooldown_telemetry_item(state, now=1000.0 + 60.0)
    assert cd["status"] == "cooldown" and cd["used_percent"] > 0

    assert maybe_send(state, ["job-2"], "sender@example.com", "recipient@example.com", sent.append, now=1000.0 + MIN_INTERVAL + 1.0) is True
    assert len(sent) == 1
    assert b"Retrieve authorised work" in sent[0]


def test_dotmail_notifier_and_client_room_aware_e2e(live_hub, tmp_path: Path) -> None:
    base = live_hub["base_url"]
    admin = HubClient(base, live_hub["admin_token"])
    dot_agent = HubClient(base, live_hub["agent_tokens"]["dot"])
    neon_agent = HubClient(base, live_hub["agent_tokens"]["neon"])

    admin.post("/api/v2/projects", {"slug": "agent-bus", "kind": "discussion", "title": "Agent Bus", "default_team": ["dot", "neon"]})
    test_chat = admin.post(
        "/api/v2/chats",
        {"project_id": "agent-bus", "slug": "emmy-dotmail-test", "title": "Test", "membership_mode": "custom", "participants": ["dot", "neon"]},
    )["chat"]
    open_chat = admin.post(
        "/api/v2/chats",
        {"project_id": "agent-bus", "slug": "general", "title": "General", "membership_mode": "custom", "participants": ["dot", "neon"]},
    )["chat"]

    w = admin.post("/api/v2/workers", {"worker_id": "dot@cloud:email-v1", "agent_id": "dot", "location": "cloud"})
    dot_worker = HubClient(base, w["token"])

    # Peer message in owner-only test room must NOT trigger wake mail
    neon_agent.post(f"/api/v2/chats/{test_chat['chat_id']}/messages", {"to": ["dot"], "body": "Peer ping"})

    cfg = {
        "mode": "room_aware",
        "agent_id": "dot",
        "worker_id": "dot@cloud:email-v1",
        "server_url": base,
        "sender": "bus@example.com",
        "recipient": "dot@example.com",
        "allowed_projects": ["agent-bus"],
        "senders": ["deepak", "neon"],
        "owner_only_rooms": ["agent-bus/emmy-dotmail-test"],
    }
    sent_mails: list[bytes] = []
    notifier = DotmailNotifier(
        cfg,
        tmp_path / "wake-state.json",
        worker_client=dot_worker,
        agent_client=dot_agent,
        send_fn=sent_mails.append,
    )
    assert notifier.tick(now=time.time()) is False
    assert sent_mails == []

    # Owner message in open room triggers exactly one content-free wake mail and cooldown telemetry
    admin.post(f"/api/v2/chats/{open_chat['chat_id']}/messages", {"to": ["dot"], "body": "Secret body text"})
    assert notifier.tick(now=time.time()) is True
    assert len(sent_mails) == 1
    assert b"Secret body text" not in sent_mails[0]

    # Client skips unauthorized peer job in owner-only test room and claims owner job in open room
    client = DotmailClient(cfg, tmp_path / "pending.json", worker_client=dot_worker, agent_client=dot_agent)
    req = client.get_request()
    assert req is not None
    assert req["room"] == "general"
    assert req["from_owner"] is True
    assert req["owner_authorized_action"] is True
    assert req["workspace_access"] == "chat_only"

    rep = client.reply("Acknowledged cleanly.")
    assert rep["chat_id"] == open_chat["chat_id"]
    assert not (tmp_path / "pending.json").exists()

    # Next claim skips the unauthorized peer job in owner-only test room cleanly
    assert client.get_request() is None
    assert not (tmp_path / "pending.json").exists()

    # Verify peer job was marked skipped without failure system_event
    test_jobs = admin.get(f"/api/v2/jobs?chat_id={test_chat['chat_id']}")["jobs"]
    assert test_jobs[0]["state"] == "skipped"
    test_msgs = admin.get(f"/api/v2/chats/{test_chat['chat_id']}/messages")["messages"]
    assert not any(m["kind"] == "system_event" for m in test_msgs)
    open_jobs = admin.get(f"/api/v2/jobs?chat_id={open_chat['chat_id']}")["jobs"]
    assert open_jobs[0]["state"] == "succeeded"

    # Strict chat_only enforcement rejects local workspace jobs
    with pytest.raises(ValueError, match="local workspace access"):
        client.validate_job_scope({"agent_id": "dot", "workspace_access": "read_only", "project_id": "agent-bus", "chat_slug": "general"})
