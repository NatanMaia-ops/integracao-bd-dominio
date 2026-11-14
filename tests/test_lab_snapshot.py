"""Testes simulados do ensaio SNAPSHOT opt-in."""

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from integracao_bd_dominio.database import open_connection

module_path = Path(__file__).with_name("lab_snapshot.py")
spec = importlib.util.spec_from_file_location("lab_snapshot", module_path)
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)


@pytest.fixture
def authorized_lab(monkeypatch):
    values = {
        "IBD_LAB_SNAPSHOT_RUN": "yes",
        "IBD_LAB_AUTHORIZED": "yes",
        "IBD_DB_SERVER": "IBD_M32_LAB",
        "IBD_DB_NAME": "contabil_atual",
        "IBD_DB_DRIVER": "SQL Anywhere 17",
        "IBD_DB_USER": "synthetic-user",
        "IBD_DB_PASSWORD": "synthetic-secret",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("IBD_DB_HOST", raising=False)


def fake_connection(monkeypatch, *, values=None):
    connection = MagicMock()
    connection.cursor.return_value.fetchone.side_effect = values or [
        ("snapshot",),
        ("snapshot",),
        (1,),
        ("snapshot",),
    ]
    monkeypatch.setattr(
        lab,
        "open_connection",
        lambda config: open_connection(config, connect_fn=lambda _: connection),
    )
    return connection


def test_snapshot_accepted(authorized_lab, monkeypatch, capsys):
    connection = fake_connection(monkeypatch)
    lab.test_authorized_local_snapshot_isolation()
    assert capsys.readouterr().out == "validacao_snapshot: OK\n"
    assert [
        call.args[0] for call in connection.cursor.return_value.execute.call_args_list
    ] == [
        "SELECT CONNECTION_PROPERTY('isolation_level')",
        "SELECT CONNECTION_PROPERTY('isolation_level')",
        "SELECT 1",
        "SELECT CONNECTION_PROPERTY('isolation_level')",
    ]
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()


def test_snapshot_rejected_by_odbc(authorized_lab, monkeypatch, capsys):
    connection = fake_connection(monkeypatch)
    connection.set_attr.side_effect = RuntimeError("PWD=synthetic-secret")
    with pytest.raises(pytest.fail.Exception, match="SNAPSHOT não comprovado"):
        lab.test_authorized_local_snapshot_isolation()
    assert "synthetic-secret" not in capsys.readouterr().out
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()


def test_unexpected_property(authorized_lab, monkeypatch):
    connection = fake_connection(monkeypatch, values=[("read committed",)])
    with pytest.raises(pytest.fail.Exception, match="SNAPSHOT não comprovado"):
        lab.test_authorized_local_snapshot_isolation()
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()


def test_select_failure(authorized_lab, monkeypatch):
    connection = fake_connection(monkeypatch)

    def execute(sql):
        if sql == "SELECT 1":
            raise RuntimeError("PWD=synthetic-secret")

    connection.cursor.return_value.execute.side_effect = execute
    with pytest.raises(pytest.fail.Exception, match="SNAPSHOT não comprovado"):
        lab.test_authorized_local_snapshot_isolation()
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()


def test_rollback_failure_still_closes(authorized_lab, monkeypatch):
    connection = fake_connection(monkeypatch)
    connection.rollback.side_effect = RuntimeError("PWD=synthetic-secret")
    with pytest.raises(pytest.fail.Exception, match="SNAPSHOT não comprovado"):
        lab.test_authorized_local_snapshot_isolation()
    connection.close.assert_called_once()


def test_disabled_without_explicit_flag(monkeypatch):
    monkeypatch.delenv("IBD_LAB_SNAPSHOT_RUN", raising=False)
    with pytest.raises(pytest.skip.Exception):
        lab.test_authorized_local_snapshot_isolation()


def test_remote_destination_rejected(authorized_lab, monkeypatch):
    monkeypatch.setenv("IBD_DB_HOST", "remote.example")
    connection = MagicMock()
    monkeypatch.setattr(lab, "open_connection", connection)
    with pytest.raises(pytest.fail.Exception, match="não autorizados"):
        lab.test_authorized_local_snapshot_isolation()
    connection.assert_not_called()
