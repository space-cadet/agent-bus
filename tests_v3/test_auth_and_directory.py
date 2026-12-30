"""Tests for auth cookies, CSRF, pairing codes, devices, credentials, and directory."""

from __future__ import annotations

from agent_hub.server.auth import LEGACY_SESSION_COOKIE_NAME, sign_session
from tests_v3.conftest import bearer


def test_cookie_login_csrf_and_legacy_cookie_compat(hub) -> None:
    c = hub["client"]
    admin_tok = hub["admin_token"]

    # Unauthenticated fails 401
    assert c.get("/api/v2/auth/me").status_code == 401

    # Login sets HttpOnly agenthub_session cookie
    r = c.post("/api/v2/auth/login", json={"token": admin_tok})
    assert r.status_code == 200
    assert "agenthub_session" in r.cookies

    # Read works with cookie alone
    assert c.get("/api/v2/auth/me").status_code == 200

    # Mutation via cookie requires CSRF header
    r_no_csrf = c.post("/api/v2/chats", json={"title": "Blocked"})
    assert r_no_csrf.status_code == 403

    r_new_csrf = c.post("/api/v2/chats", json={"title": "Allowed New"}, headers={"X-Agent-Hub": "1"})
    assert r_new_csrf.status_code == 200

    r_legacy_csrf = c.post("/api/v2/chats", json={"title": "Allowed Legacy"}, headers={"X-Agent-Bus-Hub": "1"})
    assert r_legacy_csrf.status_code == 200

    # Clear cookie and verify legacy agentbus_session cookie signed with same secret is accepted
    c.cookies.clear()
    secret = hub["svc"].auth.session_secret
    import time
    legacy_val = sign_session(secret, int(time.time()), legacy=True)
    c.cookies.set(LEGACY_SESSION_COOKIE_NAME, legacy_val)
    assert c.get("/api/v2/auth/me").status_code == 200


def test_pairing_device_registration_and_revocation(hub) -> None:
    c = hub["client"]
    h = hub["admin_headers"]

    pr = c.post("/api/v2/auth/pairing-codes", headers=h)
    assert pr.status_code == 200
    code = pr.json()["code"]
    assert pr.json()["pair_uri"].startswith("agenthub://pair?")

    # One-time pairing succeeds
    reg = c.post(
        "/api/v2/auth/devices/register",
        json={"code": code, "device_id": "pixel-9-pro", "name": "Deepak Phone", "platform": "android"},
    )
    assert reg.status_code == 200
    dev_tok = reg.json()["token"]
    assert c.get("/api/v2/auth/me", headers=bearer(dev_tok)).json()["principal"]["is_owner"] is True

    # Reuse fails
    assert c.post("/api/v2/auth/devices/register", json={"code": code, "device_id": "pixel-9-pro"}).status_code == 401

    # Remove revokes token immediately
    assert c.delete("/api/v2/auth/devices/pixel-9-pro", headers=h).status_code == 200
    assert c.get("/api/v2/auth/me", headers=bearer(dev_tok)).status_code == 401


def test_directory_and_alias_collisions(hub) -> None:
    c = hub["client"]
    h = hub["admin_headers"]
    neon_h = bearer(hub["agent_tokens"]["neon"])

    # Owner sees aliases; agent sees clean directory without aliases or admin write
    owner_dir = c.get("/api/v2/directory", headers=h).json()["agents"]
    neon_entry = next(a for a in owner_dir if a["id"] == "neon")
    assert "gemini" in neon_entry["aliases"]

    agent_dir = c.get("/api/v2/directory", headers=neon_h).json()["agents"]
    assert all("aliases" not in a for a in agent_dir)
    assert c.post("/api/v2/directory/aliases", json={"alias": "foo", "agent_id": "neon"}, headers=neon_h).status_code == 403

    # Alias colliding with canonical agent id rejected
    assert c.post("/api/v2/directory/aliases", json={"alias": "codex", "agent_id": "neon"}, headers=h).status_code == 409
    # Alias already mapped to different agent rejected
    assert c.post("/api/v2/directory/aliases", json={"alias": "gemini", "agent_id": "codex"}, headers=h).status_code == 409
