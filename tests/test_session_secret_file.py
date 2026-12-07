"""Segredos e identidades sintéticos; sem infraestrutura externa."""
import re

import pytest
from fastapi.testclient import TestClient

from integracao_bd_dominio.identity_store import IdentityStore
from integracao_bd_dominio.web import _session_secret, create_app


SECRET = "synthetic-session-key-0123456789-abcdef"
OTHER = "another-synthetic-session-key-0123456789"


@pytest.fixture
def config(monkeypatch, tmp_path):
    db = IdentityStore.initialize(tmp_path / "identities.sqlite3")
    db.bootstrap_admin("admin", "synthetic-password")
    monkeypatch.setenv("IBD_WEB_AUTH_MODE", "individual")
    monkeypatch.setenv("IBD_IDENTITY_SQLITE_PATH", str(db.path))
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.delenv("IBD_WEB_SESSION_SECRET", raising=False)
    monkeypatch.delenv("IBD_WEB_SESSION_SECRET_FILE", raising=False)
    return tmp_path


@pytest.mark.parametrize("suffix", [b"", b"\n", b"\r\n"])
def test_file_valid_and_optional_final_newline(config, monkeypatch, suffix):
    path = config / "key"
    path.write_bytes(SECRET.encode() + suffix)
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET_FILE", str(path))
    assert _session_secret() == SECRET
    assert create_app()


def test_existing_env_and_missing_secret(config, monkeypatch):
    with pytest.raises(RuntimeError):
        create_app()
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", SECRET)
    assert create_app()


@pytest.mark.parametrize("value", ["", SECRET])
def test_both_sources_rejected_even_if_one_empty(config, monkeypatch, value):
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", value)
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET_FILE", str(config / "key"))
    with pytest.raises(RuntimeError, match="apenas uma"):
        create_app()


@pytest.mark.parametrize("raw", [b"", b"  ", b"x" * 4097, b"\xff", b"secret\x00invalid", b"a\nb"])
def test_invalid_file_rejected_without_content_leak(config, monkeypatch, raw, capsys):
    path = config / "key"
    path.write_bytes(raw)
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET_FILE", str(path))
    with pytest.raises(RuntimeError) as error:
        create_app()
    assert "secret" not in str(error.value)
    assert "secret" not in repr(capsys.readouterr())


def test_missing_and_read_error_are_generic(config, monkeypatch):
    path = config / "key"
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET_FILE", str(path))
    with pytest.raises(RuntimeError) as error:
        create_app()
    assert str(path) not in str(error.value)
    path.write_text(SECRET, encoding="utf-8")
    def denied(*args, **kwargs):
        raise PermissionError(SECRET)
    monkeypatch.setattr("integracao_bd_dominio.web.os.open", denied)
    with pytest.raises(RuntimeError) as error:
        create_app()
    assert SECRET not in str(error.value)


def test_cookie_valid_until_new_app_uses_new_file_secret(config, monkeypatch):
    path = config / "key"
    path.write_text(SECRET, encoding="utf-8")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET_FILE", str(path))
    original = TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    token = re.search(r'name="csrf" value="([^"]+)"', original.get("/login").text).group(1)
    assert original.post("/login", data={"user": "admin", "password": "synthetic-password", "csrf": token},
                         follow_redirects=False).status_code == 303
    cookie = original.cookies.get("ibd5_session")
    assert original.get("/", follow_redirects=False).status_code == 200
    path.write_text(OTHER, encoding="utf-8")
    # Existing instance keeps its initial secret; only a new instance sees the change.
    assert original.get("/", follow_redirects=False).status_code == 200
    new = TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    new.cookies.set("ibd5_session", cookie, domain="127.0.0.1", path="/")
    assert new.get("/", follow_redirects=False).status_code == 303
