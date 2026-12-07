"""Administração com identidades e dados exclusivamente sintéticos."""

import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from integracao_bd_dominio.web import create_app
from test_individual_auth import auth, login


def token(client):
    page = client.get("/admin/users")
    assert page.status_code == 200
    return re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)


def submit(client, csrf, **values):
    return client.post("/admin/users", data={"csrf": csrf, **values}, follow_redirects=False)


def test_admin_company_catalog_and_mutations_are_scoped(auth):
    store, admin, user, client = auth
    store.change_permission(admin.id, user.id, company=2, grant=True)
    assert login(client, "admin", "synthetic-admin").status_code == 303
    page = client.get("/admin/users").text
    assert "Empresa Exemplo A" not in page and "Empresa Exemplo B" not in page
    csrf = token(client)
    for action in ("grant", "revoke"):
        assert submit(client, csrf, action="company", user_id=user.id, company="2", value=action).status_code == 403
    assert submit(client, csrf, action="password", user_id=user.id, password="synthetic-new").status_code == 403
    assert store.authenticate("alice", "synthetic-password") is not None
    assert store.permissions(user.id)[1] == frozenset({2})

    store.change_permission(admin.id, admin.id, company=1, grant=True)
    page = client.get("/admin/users").text
    assert "Empresa Exemplo A" in page and "Empresa Exemplo B" not in page
    assert submit(client, csrf, action="company", user_id=user.id, company="1", value="grant").status_code == 303
    assert store.permissions(user.id)[1] == frozenset({1, 2})
    assert submit(client, "bad", action="company", user_id=user.id, company="1", value="grant").status_code == 403


def test_company_access_rechecked_inside_mutation(auth, monkeypatch):
    store, admin, user, client = auth
    store.change_permission(admin.id, admin.id, company=1, grant=True)
    assert login(client, "admin", "synthetic-admin").status_code == 303
    csrf = token(client)
    original = type(store).change_permission
    def raced(self, actor, target, **kwargs):
        original(self, actor, actor, company=1, grant=False)
        return original(self, actor, target, **kwargs)
    monkeypatch.setattr(type(store), "change_permission", raced)
    response = submit(client, csrf, action="company", user_id=user.id, company="1", value="grant")
    assert response.status_code == 403
    assert store.permissions(user.id)[1] == frozenset()


def test_admin_create_and_manage_permissions(auth):
    store, admin, user, client = auth
    store.change_permission(admin.id, admin.id, company=42, grant=True)
    assert login(client, "admin", "synthetic-admin").status_code == 303
    assert client.get("/vacations").status_code == 403
    csrf = token(client)
    assert submit(client, csrf, action="create", login="bob", password="synthetic-bob").status_code == 303
    bob = store.get_by_login("bob")
    assert bob and not bob.administrator
    for module in ("asos", "vacations"):
        assert submit(client, csrf, action="module", user_id=bob.id, module=module, value="grant").status_code == 303
    assert submit(client, csrf, action="company", user_id=bob.id, company="42", value="grant").status_code == 303
    assert store.permissions(bob.id) == (frozenset({"asos", "vacations"}), frozenset({42}))
    assert store.permissions(user.id) == (frozenset(), frozenset())
    original = store.get_user(bob.id).session_version
    assert submit(client, csrf, action="module", user_id=bob.id, module="asos", value="revoke").status_code == 303
    assert not store.is_session_valid(bob.id, original)
    assert submit(client, csrf, action="company", user_id=bob.id, company="42", value="revoke").status_code == 303
    assert submit(client, csrf, action="active", user_id=bob.id, value="revoke").status_code == 303
    assert not store.get_user(bob.id).active
    assert submit(client, csrf, action="active", user_id=bob.id, value="grant").status_code == 303
    assert submit(client, csrf, action="password", user_id=bob.id, password="new-synthetic").status_code == 303
    assert store.authenticate("bob", "new-synthetic") is not None
    page = client.get("/admin/users").text
    assert "bob" in page and "new-synthetic" not in page and "$argon2" not in page


def test_admin_checks_csrf_unexpected_fields_and_last_admin(auth):
    store, admin, user, client = auth
    assert login(client, "admin", "synthetic-admin").status_code == 303
    csrf = token(client)
    assert submit(client, "bad", action="active", user_id=user.id, value="revoke").status_code == 403
    assert client.post("/admin/users", data={"action": "create", "login": "evil", "password": "synthetic"}).status_code == 403
    assert submit(client, csrf, action="create", login="evil", password="synthetic", administrator="1").status_code == 400
    assert submit(client, csrf, action="create", login="evil", password="synthetic", actor=admin.id).status_code == 400
    assert submit(client, csrf, action="active", user_id=admin.id, value="revoke").status_code == 400
    assert store.get_user(admin.id).active
    assert store.get_by_login("evil") is None
    with pytest.raises(ValueError):
        store.set_administrator(admin.id, admin.id, False)


def test_common_user_cannot_access_admin(auth):
    _, _, _, client = auth
    assert login(client).status_code == 303
    assert client.get("/admin/users").status_code == 403
    assert client.post("/admin/users", data={"csrf": "anything"}).status_code == 403


def test_competing_admin_deactivation_keeps_one(auth):
    store, admin, user, _ = auth
    store.set_administrator(admin.id, user.id, True)
    user = store.get_user(user.id)
    def disable(pair):
        actor, target = pair
        try:
            store.set_active(actor, target, False)
            return True
        except (ValueError, PermissionError):
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(disable, [(admin.id, user.id), (user.id, admin.id)]))
    assert sum(results) == 1
    assert sum(store.get_user(uid).active for uid in (admin.id, user.id)) == 1


def test_admin_storage_failure_is_sanitized(auth, monkeypatch):
    store, _, _, client = auth
    assert login(client, "admin", "synthetic-admin").status_code == 303
    def fail(*args):
        raise sqlite3.OperationalError("secret-internal-detail")
    monkeypatch.setattr(type(store), "list_user_access", fail)
    response = client.get("/admin/users")
    assert response.status_code == 503 and "secret-internal-detail" not in response.text


def test_legacy_has_no_admin_routes(auth, monkeypatch):
    monkeypatch.setenv("IBD_WEB_AUTH_MODE", "legacy")
    client = TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    assert login(client, "legacy", "legacy-password").status_code == 303
    assert client.get("/admin/users").status_code == 404
    assert client.post("/admin/users").status_code == 404


def test_admin_promotion_and_revocation_revoke_target_sessions(auth):
    store, admin, user, client = auth
    store.change_permission(admin.id, user.id, module="asos", grant=True)
    store.change_permission(admin.id, user.id, company=42, grant=True)
    permissions = (frozenset({"asos"}), frozenset({42}))
    other = TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50001))
    assert login(other).status_code == 303
    assert login(client, "admin", "synthetic-admin").status_code == 303
    csrf = token(client)
    assert "Conceder administração" in client.get("/admin/users").text
    version = store.get_user(user.id).session_version
    assert submit(client, csrf, action="administrator", user_id=user.id, value="grant").status_code == 303
    assert store.get_user(user.id).administrator
    assert not store.is_session_valid(user.id, version)
    assert store.permissions(user.id) == permissions
    assert other.get("/", follow_redirects=False).status_code == 303
    assert login(other).status_code == 303
    assert other.get("/admin/users").status_code == 200
    promoted_version = store.get_user(user.id).session_version
    assert submit(client, csrf, action="administrator", user_id=user.id, value="revoke").status_code == 303
    assert not store.get_user(user.id).administrator
    assert not store.is_session_valid(user.id, promoted_version)
    assert other.get("/", follow_redirects=False).status_code == 303
    assert store.permissions(user.id) == permissions
    assert store.get_user(admin.id).administrator


def test_admin_change_guards_and_invalid_targets(auth):
    store, admin, user, client = auth
    assert login(client, "admin", "synthetic-admin").status_code == 303
    csrf = token(client)
    action = {"action": "administrator", "user_id": user.id, "value": "grant"}
    assert submit(client, "bad", **action).status_code == 403
    assert client.post("/admin/users", data=action).status_code == 403
    assert submit(client, csrf, **action, actor=admin.id).status_code == 400
    assert submit(client, csrf, **action, actor_version="1").status_code == 400
    assert submit(client, csrf, action="administrator", user_id=admin.id, value="revoke").status_code == 400
    assert submit(client, csrf, action="administrator", user_id="absent", value="grant").status_code == 400
    store.set_active(admin.id, user.id, False)
    assert submit(client, csrf, **action).status_code == 400
    assert not store.get_user(user.id).administrator
    assert store.get_user(admin.id).administrator


def test_unprivileged_cannot_promote_self_or_other(auth):
    store, admin, user, client = auth
    assert login(client).status_code == 303
    for target in (user.id, admin.id):
        assert submit(client, "fake", action="administrator", user_id=target, value="grant").status_code == 403
    assert not store.get_user(user.id).administrator


def test_stale_actor_version_is_revalidated_transactionally(auth):
    store, admin, user, client = auth
    assert login(client, "admin", "synthetic-admin").status_code == 303
    csrf = token(client)
    old_version = admin.session_version
    store.replace_password(admin.id, admin.id, "new-admin-password")
    with pytest.raises(PermissionError):
        store.set_administrator(admin.id, user.id, True, actor_version=old_version)
    response = submit(client, csrf, action="administrator", user_id=user.id, value="grant")
    assert response.status_code == 303 and response.headers["location"].startswith("/login")
    assert not store.get_user(user.id).administrator


def test_actor_revoked_after_request_authentication_is_denied(auth, monkeypatch):
    store, admin, user, client = auth
    assert login(client, "admin", "synthetic-admin").status_code == 303
    csrf = token(client)
    original = type(store).set_administrator
    def raced(self, actor, target, value, *, actor_version=None):
        self.replace_password(actor, actor, "revoked-during-request")
        return original(self, actor, target, value, actor_version=actor_version)
    monkeypatch.setattr(type(store), "set_administrator", raced)
    assert submit(client, csrf, action="administrator", user_id=user.id, value="grant").status_code == 403
    assert not store.get_user(user.id).administrator
