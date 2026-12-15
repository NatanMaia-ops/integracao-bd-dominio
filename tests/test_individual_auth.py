"""Sessões individuais sintéticas e separação explícita do modo legado."""

import re
import time

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from integracao_bd_dominio.identity_store import IdentityStore
from integracao_bd_dominio.web import authenticated_actor_id, create_app


@pytest.fixture
def auth(monkeypatch, tmp_path):
    store = IdentityStore.initialize(tmp_path / "identity.sqlite3")
    admin = store.bootstrap_admin("admin", "synthetic-admin")
    user = store.create_user(admin.id, "alice", "synthetic-password")
    monkeypatch.setenv("IBD_WEB_AUTH_MODE", "individual")
    monkeypatch.setenv("IBD_IDENTITY_SQLITE_PATH", str(store.path))
    monkeypatch.setenv("IBD_WEB_USER", "legacy")
    monkeypatch.setenv("IBD_WEB_PASSWORD", "legacy-password")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", "synthetic-session-secret-0123456789abcdef")
    monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", '{"alice":[1]}')
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    app = create_app()

    @app.get("/synthetic-actor")
    def actor(request: Request):
        return {"id": authenticated_actor_id(request)}

    client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    return store, admin, user, client


def login(client, user="alice", password="synthetic-password"):
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(1)
    return client.post("/login", data={"user": user, "password": password, "csrf": token}, follow_redirects=False)


def test_individual_login_and_actor_from_session(auth):
    store, admin, user, client = auth
    response = login(client)
    assert response.status_code == 303
    header = response.headers["set-cookie"].lower()
    assert "httponly" in header and "samesite=strict" in header
    assert "synthetic-password" not in header and "argon2" not in header
    assert client.get("/synthetic-actor", params={"user_id": admin.id}).json() == {"id": user.id}
    assert client.get("/vacations?company=1").status_code == 403


@pytest.mark.parametrize("user,password", [("alice", "wrong"), ("missing", "wrong"), ("legacy", "legacy-password")])
def test_invalid_login_has_generic_response_and_no_legacy_fallback(auth, user, password):
    _, _, _, client = auth
    response = login(client, user, password)
    assert response.status_code == 401 and "Credenciais inválidas" in response.text
    assert client.get("/", follow_redirects=False).status_code == 303


def test_deactivation_password_revocation_and_database_failure(auth):
    store, admin, user, client = auth
    assert login(client).status_code == 303
    store.replace_password(admin.id, user.id, "new-synthetic-password")
    assert client.get("/", follow_redirects=False).status_code == 303
    assert login(client, password="new-synthetic-password").status_code == 303
    store.set_active(admin.id, user.id, False)
    assert client.get("/", follow_redirects=False).status_code == 303
    assert login(client, password="new-synthetic-password").status_code == 401
    store.set_active(admin.id, user.id, True)
    assert login(client, password="new-synthetic-password").status_code == 303
    store.path.rename(store.path.with_suffix(".unavailable"))
    assert client.get("/", follow_redirects=False).status_code == 303
    assert login(client, "legacy", "legacy-password").status_code == 401


def test_expired_cookie_and_csrf(auth, monkeypatch):
    _, _, _, client = auth
    assert client.post("/login", data={"user": "alice", "password": "synthetic-password", "csrf": "bad"}).status_code == 403
    assert login(client).status_code == 303
    now = time.time()
    monkeypatch.setattr("itsdangerous.timed.time.time", lambda: now + 100000)
    assert client.get("/", follow_redirects=False).status_code == 303


def test_individual_config_required_and_invalid_mode_fails(monkeypatch, auth):
    monkeypatch.delenv("IBD_IDENTITY_SQLITE_PATH")
    with pytest.raises(RuntimeError):
        create_app()
    monkeypatch.setenv("IBD_WEB_AUTH_MODE", "unsupported")
    with pytest.raises(RuntimeError):
        create_app()


def test_no_cross_mode_cookie_reuse(auth, monkeypatch):
    _, _, _, client = auth
    assert login(client).status_code == 303
    cookie = client.cookies.get("ibd5_session")
    monkeypatch.setenv("IBD_WEB_AUTH_MODE", "legacy")
    legacy = TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    legacy.cookies.set("ibd5_session", cookie, domain="127.0.0.1", path="/")
    assert legacy.get("/", follow_redirects=False).status_code == 303
    assert login(legacy, "legacy", "legacy-password").status_code == 303
    legacy_cookie = legacy.cookies.get("ibd5_session")
    client.cookies.set("ibd5_session", legacy_cookie, domain="127.0.0.1", path="/")
    assert client.get("/", follow_redirects=False).status_code == 303


def test_production_cookie_secure_and_no_identity_file(monkeypatch, auth, tmp_path):
    _, _, _, _ = auth
    monkeypatch.setenv("IBD_WEB_ENV", "production")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", "synthetic-strong-secret-0123456789-abcdef-GHIJKL")
    missing = tmp_path / "missing.sqlite3"
    monkeypatch.setenv("IBD_IDENTITY_SQLITE_PATH", str(missing))
    client = TestClient(create_app(), base_url="https://127.0.0.1", client=("127.0.0.1", 50000))
    response = client.get("/login")
    assert "secure" in response.headers["set-cookie"].lower()
    assert login(client, "legacy", "legacy-password").status_code == 401
    assert not missing.exists()
