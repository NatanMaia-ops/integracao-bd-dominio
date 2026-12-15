"""Identidades sintéticas em SQLite dedicado, sem integração ao painel."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from integracao_bd_dominio.identity_store import IdentityStore, normalize_login


@pytest.fixture
def store(tmp_path):
    result = IdentityStore.initialize(tmp_path / "identity.sqlite3")
    admin = result.bootstrap_admin("Admin", "senha-admin-sintetica")
    return result, admin


def test_normalization_creation_and_no_plaintext(store):
    db, admin = store
    user = db.create_user(admin.id, "  Alice.TEST  ", "senha-sintetica")
    assert user.login == "alice.test" and db.get_by_login(" ALICE.TEST ") == user
    assert "senha-sintetica" not in repr(user)
    with sqlite3.connect(db.path) as connection:
        digest = connection.execute("SELECT password_hash FROM users WHERE id=?", (user.id,)).fetchone()[0]
    assert digest.startswith("$argon2id$") and "senha-sintetica" not in digest
    with pytest.raises(sqlite3.IntegrityError):
        db.create_user(admin.id, "alice.test", "outra-senha")
    for invalid in ("", "a b", "José", True):
        with pytest.raises(ValueError):
            normalize_login(invalid)


def test_credentials_permissions_and_revocation(store):
    db, admin = store
    user = db.create_user(admin.id, "alice", "sintetica-um")
    other = db.create_user(admin.id, "bob", "sintetica-dois")
    assert db.authenticate("ALICE", "sintetica-um") == user
    assert db.authenticate("ALICE", "incorreta") is None
    assert db.authenticate("inexistente", "incorreta") is None
    assert not db.may_access(admin.id, admin.session_version, "asos", 1)
    assert not db.may_access(user.id, user.session_version, "asos", 1)
    db.change_permission(admin.id, user.id, module="asos", grant=True)
    db.change_permission(admin.id, user.id, company=1, grant=True)
    assert db.may_access(user.id, user.session_version, "asos", 1)
    assert not db.may_access(user.id, user.session_version, "vacations", 1)
    assert not db.may_access(user.id, user.session_version, "asos", 2)
    assert db.permissions(other.id) == (frozenset(), frozenset())
    db.change_permission(admin.id, user.id, module="asos", grant=False)
    assert not db.is_session_valid(user.id, user.session_version)
    current = db.get_user(user.id)
    db.change_permission(admin.id, user.id, module="asos", grant=True)
    db.change_permission(admin.id, user.id, company=1, grant=False)
    assert not db.is_session_valid(user.id, current.session_version)
    current = db.get_user(user.id)
    db.replace_password(admin.id, user.id, "sintetica-nova")
    assert not db.is_session_valid(user.id, current.session_version)
    assert db.authenticate("alice", "sintetica-um") is None
    assert db.authenticate("alice", "sintetica-nova") is not None
    current = db.get_user(user.id)
    db.set_active(admin.id, user.id, False)
    assert db.authenticate("alice", "sintetica-nova") is None
    assert db.permissions(user.id) == (frozenset(), frozenset())
    assert not db.is_session_valid(user.id, current.session_version)
    db.set_active(admin.id, user.id, True)
    assert not db.is_session_valid(user.id, current.session_version)


def test_explicit_admin_transaction_and_integrity(store):
    db, admin = store
    user = db.create_user(admin.id, "alice", "senha-sintetica")
    with pytest.raises(PermissionError):
        db.set_administrator(user.id, user.id, True)
    with pytest.raises(PermissionError):
        db.change_permission(user.id, user.id, company=1, grant=True)
    with pytest.raises(ValueError):
        db.change_permission(admin.id, user.id, company=True, grant=True)
    with pytest.raises(ValueError):
        db.change_permission(admin.id, user.id, module="unknown", grant=True)
    db.set_administrator(admin.id, user.id, True)
    user = db.get_user(user.id)
    assert user.administrator and db.permissions(user.id) == (frozenset(), frozenset())
    assert not db.may_access(user.id, user.session_version, "asos", 1)
    with pytest.raises(PermissionError):
        db.bootstrap_admin("outro", "senha")
    with pytest.raises(FileExistsError):
        IdentityStore.initialize(db.path)


def test_reopen_failure_closed_and_preserve_existing(tmp_path, store):
    db, admin = store
    user = db.create_user(admin.id, "alice", "senha-sintetica")
    db.change_permission(admin.id, user.id, module="vacations", grant=True)
    db.change_permission(admin.id, user.id, company=7, grant=True)
    reopened = IdentityStore(db.path)
    assert reopened.may_access(user.id, user.session_version, "vacations", 7)
    absent = IdentityStore(tmp_path / "absent.sqlite3")
    assert not absent.may_access(user.id, user.session_version, "vacations", 7)
    assert not absent.is_session_valid(user.id, user.session_version)
    assert absent.authenticate("alice", "senha-sintetica") is None
    assert not absent.path.exists()
    existing = tmp_path / "other.sqlite3"
    existing.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        IdentityStore.initialize(existing)
    assert existing.read_bytes() == b"existing"
    foreign = IdentityStore(existing)
    assert foreign.authenticate("alice", "senha-sintetica") is None
    assert not foreign.may_access(user.id, user.session_version, "vacations", 7)
    assert not foreign.is_session_valid(user.id, user.session_version)


def test_concurrent_grants_unique_and_reopen(store):
    db, admin = store
    user = db.create_user(admin.id, "alice", "senha-sintetica")
    def grant(_):
        db.change_permission(admin.id, user.id, company=42, grant=True)
    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(grant, range(12)))
    assert IdentityStore(db.path).permissions(user.id)[1] == frozenset({42})
