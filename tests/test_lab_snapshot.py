"""Testes simulados do ensaio SNAPSHOT opt-in."""

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock, call

import pytest
from lab_integration import EXPECTED_FILE, IDENTITY_SQL
from lab_snapshot_diagnostic import AVAILABILITY_SQL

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
        "IBD_LAB_EXPECTED_DB_FILE": str(EXPECTED_FILE),
        "IBD_DB_SERVER": "IBD_M32_LAB",
        "IBD_DB_NAME": "contabil_atual",
        "IBD_DB_DRIVER": "SQL Anywhere 17",
        "IBD_DB_USER": "synthetic-user",
        "IBD_DB_PASSWORD": "synthetic-secret",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("IBD_DB_HOST", raising=False)


def fake_connection(monkeypatch, *, values=None, state="ON", identity=None):
    connection = MagicMock()
    connection.cursor.return_value.fetchone.side_effect = [
        identity or ("IBD_M32_LAB", "contabil_atual", str(EXPECTED_FILE)),
        (state,),
        *(values or [("snapshot",), ("snapshot",), (1,), ("snapshot",)]),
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
        IDENTITY_SQL,
        AVAILABILITY_SQL,
        "SELECT CONNECTION_PROPERTY('isolation_level')",
        "SELECT CONNECTION_PROPERTY('isolation_level')",
        "SELECT 1",
        "SELECT CONNECTION_PROPERTY('isolation_level')",
    ]
    assert connection.rollback.call_count == 2
    connection.close.assert_called_once()
    attribute_call = next(
        entry for entry in connection.mock_calls if entry[0] == "set_attr"
    )
    assert connection.mock_calls.index(call.rollback()) < connection.mock_calls.index(
        attribute_call
    )


def test_snapshot_rejected_by_odbc(authorized_lab, monkeypatch, capsys):
    connection = fake_connection(monkeypatch)
    connection.set_attr.side_effect = RuntimeError("PWD=synthetic-secret")
    with pytest.raises(pytest.fail.Exception, match="SNAPSHOT não comprovado"):
        lab.test_authorized_local_snapshot_isolation()
    assert "synthetic-secret" not in capsys.readouterr().out
    assert connection.rollback.call_count == 2
    connection.close.assert_called_once()


def test_unexpected_property(authorized_lab, monkeypatch):
    connection = fake_connection(monkeypatch, values=[("read committed",)])
    with pytest.raises(pytest.fail.Exception, match="SNAPSHOT não comprovado"):
        lab.test_authorized_local_snapshot_isolation()
    assert connection.rollback.call_count == 2
    connection.close.assert_called_once()


def test_select_failure(authorized_lab, monkeypatch):
    connection = fake_connection(monkeypatch)

    def execute(sql):
        if sql == "SELECT 1":
            raise RuntimeError("PWD=synthetic-secret")

    connection.cursor.return_value.execute.side_effect = execute
    with pytest.raises(pytest.fail.Exception, match="SNAPSHOT não comprovado"):
        lab.test_authorized_local_snapshot_isolation()
    assert connection.rollback.call_count == 2
    connection.close.assert_called_once()


def test_rollback_failure_still_closes(authorized_lab, monkeypatch):
    connection = fake_connection(monkeypatch)
    connection.rollback.side_effect = [None, RuntimeError("PWD=synthetic-secret")]
    connection.close.side_effect = RuntimeError("UID=synthetic-user")
    with pytest.raises(pytest.fail.Exception, match="SNAPSHOT não comprovado") as error:
        lab.test_authorized_local_snapshot_isolation()
    assert error.value.__context__ is None
    assert connection.rollback.call_count == 2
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


def test_missing_expected_file_blocks_connection(authorized_lab, monkeypatch):
    monkeypatch.delenv("IBD_LAB_EXPECTED_DB_FILE")
    opener = MagicMock()
    monkeypatch.setattr(lab, "open_connection", opener)
    with pytest.raises(pytest.fail.Exception, match="Arquivo físico autorizado"):
        lab.test_authorized_local_snapshot_isolation()
    opener.assert_not_called()


@pytest.mark.parametrize("state", ["OFF", "in_transition_to_off", None, "unexpected"])
def test_unavailable_snapshot_stops_before_attribute(
    authorized_lab, monkeypatch, state
):
    connection = fake_connection(monkeypatch, state=state)
    with pytest.raises(pytest.fail.Exception, match="SNAPSHOT não comprovado"):
        lab.test_authorized_local_snapshot_isolation()
    connection.set_attr.assert_not_called()
    assert connection.cursor.return_value.execute.call_count == 2
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()


def test_preflight_rollback_failure_closes_without_setting_attribute(
    authorized_lab, monkeypatch
):
    connection = fake_connection(monkeypatch)
    connection.rollback.side_effect = RuntimeError("PWD=synthetic-secret")
    with pytest.raises(pytest.fail.Exception, match="SNAPSHOT não comprovado") as error:
        lab.test_authorized_local_snapshot_isolation()
    assert error.value.__context__ is None
    connection.set_attr.assert_not_called()
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()


@pytest.mark.parametrize(
    "identity",
    [
        ("wrong", "contabil_atual", str(EXPECTED_FILE)),
        ("IBD_M32_LAB", "wrong", str(EXPECTED_FILE)),
        ("IBD_M32_LAB", "contabil_atual", None),
        ("IBD_M32_LAB", "contabil_atual", "wrong"),
        ("IBD_M32_LAB",),
    ],
)
def test_bad_identity_stops_before_metadata_and_attribute(
    authorized_lab, monkeypatch, identity
):
    connection = fake_connection(monkeypatch, identity=identity)
    with pytest.raises(pytest.fail.Exception, match="SNAPSHOT não comprovado"):
        lab.test_authorized_local_snapshot_isolation()
    connection.set_attr.assert_not_called()
    connection.cursor.return_value.execute.assert_called_once_with(IDENTITY_SQL)
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()
