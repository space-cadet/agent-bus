"""Tests for Agent Hub v3 static Web Hub routes and path-traversal protection."""

from __future__ import annotations

from agent_hub.server.auth import LEGACY_SESSION_COOKIE_NAME, sign_session


JS_MODULES = [
    "api.js",
    "render.js",
    "chat.js",
    "projects.js",
    "agents.js",
    "apps.js",
    "app.js",
]


def test_web_hub_root_serves_login_unauth_and_app_with_cookie(hub):
    client = hub["client"]
    admin_token = hub["admin_token"]

    r_unauth = client.get("/")
    assert r_unauth.status_code == 200
    assert "text/html" in r_unauth.headers.get("content-type", "")
    assert "no-store" in r_unauth.headers.get("cache-control", "")
    assert "./api/v2/auth/login" in r_unauth.text
    assert "./js/app.js" not in r_unauth.text

    r_login_page = client.get("/login.html")
    assert r_login_page.status_code == 200
    assert "no-store" in r_login_page.headers.get("cache-control", "")
    assert "./api/v2/auth/login" in r_login_page.text

    r_login = client.post("/api/v2/auth/login", json={"token": admin_token})
    assert r_login.status_code == 200

    r_authed = client.get("/")
    assert r_authed.status_code == 200
    assert "text/html" in r_authed.headers.get("content-type", "")
    assert "no-store" in r_authed.headers.get("cache-control", "")
    assert "./js/app.js" in r_authed.text
    assert "./v3.css" in r_authed.text


def test_web_hub_root_accepts_legacy_session_cookie(hub):
    client = hub["client"]
    secret = hub["svc"].auth.session_secret
    legacy_val = sign_session(secret, int(__import__("time").time()), legacy=True)
    client.cookies.set(LEGACY_SESSION_COOKIE_NAME, legacy_val)
    r = client.get("/")
    assert r.status_code == 200
    assert "./js/app.js" in r.text


def test_web_hub_static_assets_and_js_modules(hub):
    client = hub["client"]

    r_manifest = client.get("/manifest.json")
    assert r_manifest.status_code == 200
    assert "application/manifest+json" in r_manifest.headers.get("content-type", "")
    assert r_manifest.json()["name"] == "Agent Hub"

    for path, expected_mime in (
        ("/hub.css", "text/css"),
        ("/v3.css", "text/css"),
        ("/icon.svg", "image/svg+xml"),
    ):
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert expected_mime in resp.headers.get("content-type", ""), (path, resp.headers)

    for name in JS_MODULES:
        resp = client.get(f"/js/{name}")
        assert resp.status_code == 200, name
        assert "application/javascript" in resp.headers.get("content-type", ""), (name, resp.headers)
        assert len(resp.text) > 100


def test_web_hub_js_rejects_traversal_and_missing(hub):
    client = hub["client"]
    for bad_path in (
        "/js/../hub.js",
        "/js/..%2Fhub.js",
        "/js/..%2fhub.js",
        "/js/sub/app.js",
        "/js/missing.js",
    ):
        resp = client.get(bad_path)
        assert resp.status_code == 404, (bad_path, resp.status_code)
