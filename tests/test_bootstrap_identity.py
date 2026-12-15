"""Somente identidades sintéticas em diretórios temporários externos."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import pytest

from integracao_bd_dominio import bootstrap_identity as cli
from integracao_bd_dominio.identity_store import IdentityStore


def arguments(parent, name="identity.sqlite3", login="admin"):
    return ["--database", str(parent / name), "--approved-directory", str(parent),
            "--login", login, "--confirm-custody-reviewed"]


@pytest.fixture
def terminal(monkeypatch):
    monkeypatch.setattr(cli, "_console_safe", lambda: True)
    monkeypatch.setattr(cli.getpass, "getpass", lambda *_: "synthetic-password")


def test_create_and_authenticate_without_implicit_permissions(tmp_path, terminal, capsys):
    assert cli.main(arguments(tmp_path)) == 0
    store = IdentityStore(tmp_path / "identity.sqlite3")
    user = store.authenticate("admin", "synthetic-password")
    assert user and user.active and user.administrator
    assert store.permissions(user.id) == (frozenset(), frozenset())
    assert "synthetic-password" not in repr(capsys.readouterr())
    assert b"synthetic-password" not in store.path.read_bytes()


def test_mismatch_and_invalid_login_do_not_create(tmp_path, terminal, monkeypatch):
    calls = iter(["one", "two"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda *_: next(calls))
    assert cli.main(arguments(tmp_path)) == 1
    assert not (tmp_path / "identity.sqlite3").exists()
    assert cli.main(arguments(tmp_path, login="invalid login")) == 1


def test_no_console_rejected_before_password(tmp_path, monkeypatch):
    read = Mock(side_effect=AssertionError("password requested"))
    monkeypatch.setattr(cli, "_console_safe", lambda: False)
    monkeypatch.setattr(cli.getpass, "getpass", read)
    assert cli.main(arguments(tmp_path)) == 1
    read.assert_not_called()


@pytest.mark.parametrize("suffix", ["", "-journal", "-wal", "-shm"])
def test_existing_database_or_sidecar_preserved(tmp_path, terminal, suffix, monkeypatch):
    existing = tmp_path / ("identity.sqlite3" + suffix)
    existing.write_bytes(b"existing")
    read = Mock(side_effect=AssertionError("password requested"))
    monkeypatch.setattr(cli.getpass, "getpass", read)
    assert cli.main(arguments(tmp_path)) == 1
    assert existing.read_bytes() == b"existing"
    read.assert_not_called()


def test_relative_or_unapproved_path_rejected(tmp_path, terminal):
    args = arguments(tmp_path)
    args[1] = "relative.sqlite3"
    assert cli.main(args) == 1
    args = arguments(tmp_path)
    args[3] = str(tmp_path.parent)
    assert cli.main(args) == 1


def test_concurrent_initialization_only_one_succeeds(tmp_path, terminal):
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: cli.main(arguments(tmp_path)), range(2)))
    assert sorted(results) == [0, 1]
    assert IdentityStore(tmp_path / "identity.sqlite3").authenticate("admin", "synthetic-password")


def test_partial_failure_preserves_file_and_hides_exception(tmp_path, terminal, monkeypatch, capsys):
    def failed(path):
        Path(path).write_bytes(b"partial")
        raise OSError("synthetic-password")
    monkeypatch.setattr(cli.IdentityStore, "initialize", failed)
    assert cli.main(arguments(tmp_path)) == 1
    assert (tmp_path / "identity.sqlite3").read_bytes() == b"partial"
    assert "synthetic-password" not in repr(capsys.readouterr())


def test_unknown_password_argument_is_not_echoed(tmp_path, capsys):
    with pytest.raises(SystemExit):
        cli.main(arguments(tmp_path) + ["--password", "secret-should-not-print"])
    assert "secret-should-not-print" not in repr(capsys.readouterr())


def test_fallback_warning_fails_without_creating(tmp_path, terminal, monkeypatch):
    def warning(*_):
        import warnings
        warnings.warn("synthetic", cli.getpass.GetPassWarning)
    monkeypatch.setattr(cli.getpass, "getpass", warning)
    assert cli.main(arguments(tmp_path)) == 1
    assert not (tmp_path / "identity.sqlite3").exists()


def test_sidecar_created_during_prompt_blocks_initialization(tmp_path, terminal, monkeypatch):
    sidecar = tmp_path / "identity.sqlite3-journal"
    def prompt(*_):
        if not sidecar.exists():
            sidecar.write_bytes(b"concurrent")
        return "synthetic-password"
    monkeypatch.setattr(cli.getpass, "getpass", prompt)
    assert cli.main(arguments(tmp_path)) == 1
    assert sidecar.read_bytes() == b"concurrent"
    assert not (tmp_path / "identity.sqlite3").exists()


def test_initialization_and_bootstrap_failures_do_not_expose_secrets(tmp_path, terminal, monkeypatch, capsys):
    def fail_initialization(_):
        raise PermissionError("synthetic-password")
    monkeypatch.setattr(cli.IdentityStore, "initialize", fail_initialization)
    assert cli.main(arguments(tmp_path)) == 1
    assert not (tmp_path / "identity.sqlite3").exists()
    assert "synthetic-password" not in repr(capsys.readouterr())


def test_redirected_console_rejected(monkeypatch):
    from io import StringIO
    monkeypatch.setattr(cli.sys, "stdin", StringIO("synthetic"))
    assert not cli._console_safe()


def test_reparse_ancestor_rejected_before_prompt(tmp_path, terminal, monkeypatch):
    original_lstat = Path.lstat
    def redirected(self, *args, **kwargs):
        if self == tmp_path:
            from types import SimpleNamespace
            import stat
            return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
        return original_lstat(self, *args, **kwargs)
    monkeypatch.setattr(Path, "lstat", redirected)
    read = Mock(side_effect=AssertionError("password requested"))
    monkeypatch.setattr(cli.getpass, "getpass", read)
    assert cli.main(arguments(tmp_path)) == 1
    read.assert_not_called()
