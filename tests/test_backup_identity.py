"""Backups exclusivamente sintéticos fora do repositório."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import sqlite3
from threading import Event
from uuid import UUID

import pytest

from integracao_bd_dominio import backup_identity as backup
from integracao_bd_dominio.identity_store import IdentityStore


@pytest.fixture
def setup(tmp_path):
    source = tmp_path / "identity.sqlite3"
    dest = tmp_path / "backup"
    dest.mkdir(mode=0o700)
    db = IdentityStore.initialize(source)
    db.bootstrap_admin("admin", "synthetic-password")
    return source, dest


def test_backup_valid_and_compatible(setup):
    source, dest = setup
    name, timestamp, digest = backup.backup_identity(source, dest)
    result = dest / name
    assert datetime.fromisoformat(timestamp).tzinfo is not None
    assert hashlib.sha256(result.read_bytes()).hexdigest() == digest
    user = IdentityStore(result).authenticate("admin", "synthetic-password")
    assert user and user.administrator
    with closing(sqlite3.connect(result)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert not list(dest.glob("*.partial"))


@pytest.mark.parametrize("kind", ["absent", "corrupt", "other"])
def test_invalid_source_never_publishes(setup, tmp_path, kind):
    _, dest = setup
    source = tmp_path / "wrong.sqlite3"
    if kind == "corrupt":
        source.write_bytes(b"not sqlite")
    elif kind == "other":
        with closing(sqlite3.connect(source)) as db:
            db.execute("CREATE TABLE other(x)")
    with pytest.raises((ValueError, sqlite3.Error, OSError)):
        backup.backup_identity(source, dest)
    assert not list(dest.glob("*.sqlite3"))


def test_concurrent_writer_produces_valid_transactional_copy(setup, monkeypatch):
    source, dest = setup
    ready, finish, copying_started = Event(), Event(), Event()
    connect = sqlite3.connect
    class ReadSource:
        def __init__(self, connection):
            self.connection = connection
        def backup(self, *args, **kwargs):
            copying_started.set()
            return self.connection.backup(*args, **kwargs)
        def close(self):
            self.connection.close()
    def watched_connect(path, *args, **kwargs):
        connection = connect(path, *args, **kwargs)
        return ReadSource(connection) if kwargs.get("uri") and "mode=ro" in str(path) else connection
    monkeypatch.setattr(backup.sqlite3, "connect", watched_connect)
    def writer():
        with closing(sqlite3.connect(source)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE users SET session_version=session_version+1")
            ready.set()
            assert finish.wait(5)
            db.commit()
    with ThreadPoolExecutor(max_workers=2) as pool:
        writing = pool.submit(writer)
        assert ready.wait(5)
        copying = pool.submit(backup.backup_identity, source, dest)
        assert copying_started.wait(5)
        finish.set()
        writing.result(timeout=10)
        name, _, _ = copying.result(timeout=10)
    with closing(sqlite3.connect(dest / name)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert db.execute("SELECT session_version FROM users").fetchone()[0] in (1, 2)
    assert IdentityStore(dest / name).authenticate("admin", "synthetic-password")


def test_identity_metadata_without_schema_is_rejected(setup, tmp_path):
    _, dest = setup
    foreign = tmp_path / "forged.sqlite3"
    with closing(sqlite3.connect(foreign)) as db:
        db.execute(f"PRAGMA application_id={backup._APP_ID}")
        db.execute("PRAGMA user_version=1")
    with pytest.raises(ValueError, match="Esquema"):
        backup.backup_identity(foreign, dest)
    assert not list(dest.glob("*.sqlite3"))


def test_existing_destination_rejected_without_overwrite(setup, monkeypatch):
    source, dest = setup
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2025, 1, 1, tzinfo=timezone.utc)
    token = UUID("00000000-0000-4000-8000-000000000000")
    monkeypatch.setattr(backup, "datetime", FixedDatetime)
    monkeypatch.setattr(backup, "uuid4", lambda: token)
    prior = dest / f"identity-20250101T000000Z-{token}.sqlite3"
    prior.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        backup.backup_identity(source, dest)
    assert prior.read_bytes() == b"existing"
    assert len(list(dest.iterdir())) == 1


@pytest.mark.parametrize("stage", ["copy", "validation", "publication"])
def test_failure_preserves_old_backup_and_partial(setup, monkeypatch, stage):
    source, dest = setup
    old = dest / "old.sqlite3"
    old.write_bytes(b"prior evidence")
    if stage == "copy":
        actual = backup.sqlite3.connect
        class FailedSource:
            def backup(self, *args, **kwargs):
                raise OSError("synthetic-sensitive-value")
            def close(self):
                pass
        def connect(path, *args, **kwargs):
            if kwargs.get("uri"):
                return FailedSource()
            return actual(path, *args, **kwargs)
        monkeypatch.setattr(backup.sqlite3, "connect", connect)
    elif stage == "validation":
        monkeypatch.setattr(backup, "_check_identity", lambda _: (_ for _ in ()).throw(ValueError("invalid")))
    else:
        monkeypatch.setattr(backup.os, "link", lambda *_: (_ for _ in ()).throw(OSError("publish")))
    with pytest.raises((OSError, ValueError)):
        backup.backup_identity(source, dest)
    assert old.read_bytes() == b"prior evidence"
    assert len(list(dest.glob("*.partial"))) == 1
    assert list(dest.glob("*.sqlite3")) == [old]


def test_cli_hides_failure_details_and_unknown_arguments(setup, monkeypatch, capsys):
    source, dest = setup
    monkeypatch.setattr(backup, "backup_identity", lambda *_: (_ for _ in ()).throw(OSError("sensitive-value")))
    assert backup.main(["--database", str(source), "--backup-directory", str(dest),
                        "--confirm-custody-reviewed"]) == 1
    assert "sensitive-value" not in repr(capsys.readouterr())
    with pytest.raises(SystemExit):
        backup.main(["--unknown", "sensitive-value"])
    assert "sensitive-value" not in repr(capsys.readouterr())


def test_relative_paths_and_link_rejected(setup, tmp_path):
    source, dest = setup
    with pytest.raises(ValueError):
        backup.backup_identity("relative.sqlite3", dest)
    with pytest.raises(ValueError):
        backup.backup_identity(source, "relative")
    link = tmp_path / "link.sqlite3"
    try:
        link.symlink_to(source)
    except OSError:
        pytest.skip("Identidade local não pode criar symlink")
    with pytest.raises(ValueError):
        backup.backup_identity(link, dest)
