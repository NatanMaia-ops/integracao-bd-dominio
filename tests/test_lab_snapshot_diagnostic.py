"""Falhas categorizadas do diagnóstico sem conexão real."""

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import pyodbc
import pytest

module_path = Path(__file__).with_name("lab_snapshot_diagnostic.py")
spec = importlib.util.spec_from_file_location("lab_snapshot_diagnostic", module_path)
diagnostic = importlib.util.module_from_spec(spec)
spec.loader.exec_module(diagnostic)


def connection(*values):
    result = MagicMock()
    result.cursor.return_value.fetchone.side_effect = [(value,) for value in values]
    return result


def run_stages(fake):
    return diagnostic.snapshot_stages(object(), connect_fn=lambda _: fake)


def test_success_checks_attribute_and_closes():
    fake = connection("snapshot", "snapshot", 1, "snapshot")
    assert run_stages(fake) == []
    fake.set_attr.assert_called_once_with(pyodbc.SQL_ATTR_TXN_ISOLATION, 32)
    assert fake.autocommit is False
    assert [
        call.args[0] for call in fake.cursor.return_value.execute.call_args_list
    ] == [
        diagnostic.ISOLATION_SQL,
        diagnostic.ISOLATION_SQL,
        "SELECT 1",
        diagnostic.ISOLATION_SQL,
    ]
    fake.rollback.assert_called_once()
    fake.close.assert_called_once()


def test_open_failure_is_A():
    assert diagnostic.snapshot_stages(
        object(), connect_fn=MagicMock(side_effect=RuntimeError("PWD=secret"))
    ) == ["A_ABERTURA"]


def test_attribute_failure_is_B_and_closes():
    fake = connection()
    fake.set_attr.side_effect = RuntimeError("PWD=secret")
    assert run_stages(fake) == ["B_ATRIBUTO"]
    fake.rollback.assert_called_once()
    fake.close.assert_called_once()


def test_property_query_failure_is_C():
    fake = connection()
    fake.cursor.return_value.execute.side_effect = RuntimeError("PWD=secret")
    assert run_stages(fake) == ["C_PROPRIEDADE_INICIAL"]
    fake.close.assert_called_once()


def test_property_before_read_failure_is_C():
    fake = connection("snapshot")
    assert run_stages(fake) == ["C_PROPRIEDADE_PRE_LEITURA"]


@pytest.mark.parametrize("value", [None, "read committed", "statement-snapshot"])
def test_unexpected_property_is_D(value):
    assert run_stages(connection(value)) == ["D_ISOLAMENTO_DIFERENTE"]


def test_select_failure_is_E():
    fake = connection("snapshot", "snapshot")
    assert run_stages(fake) == ["E_SELECT_1"]
    fake.rollback.assert_called_once()


def test_final_property_failure_is_F():
    assert run_stages(connection("snapshot", "snapshot", 1)) == ["F_PROPRIEDADE_FINAL"]


def test_final_property_changed_is_F():
    assert run_stages(connection("snapshot", "snapshot", 1, "read committed")) == [
        "F_ISOLAMENTO_DIFERENTE"
    ]


def test_rollback_failure_is_G_and_close_still_runs():
    fake = connection("snapshot", "snapshot", 1, "snapshot")
    fake.rollback.side_effect = RuntimeError("PWD=secret")
    assert run_stages(fake) == ["G_ROLLBACK"]
    fake.close.assert_called_once()


def test_close_failure_is_G():
    fake = connection("snapshot", "snapshot", 1, "snapshot")
    fake.close.side_effect = RuntimeError("PWD=secret")
    assert run_stages(fake) == ["G_FECHAMENTO"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("On", "ON"),
        ("Off", "OFF"),
        ("in_transition_to_on", "TRANSICAO"),
        ("unexpected", "INDETERMINADO"),
    ],
)
def test_read_only_availability(value, expected):
    fake = connection(value)
    state, failures = diagnostic.option_state(object(), connect_fn=lambda _: fake)
    assert state == expected
    assert failures == ([] if expected != "INDETERMINADO" else ["C_DISPONIBILIDADE"])
    fake.cursor.return_value.execute.assert_called_once_with(
        diagnostic.AVAILABILITY_SQL
    )
    fake.rollback.assert_called_once()
    fake.close.assert_called_once()


def test_availability_query_failure_is_categorized():
    fake = connection()
    fake.cursor.return_value.execute.side_effect = RuntimeError("PWD=secret")
    assert diagnostic.option_state(object(), connect_fn=lambda _: fake) == (
        "INDETERMINADO",
        ["C_DISPONIBILIDADE"],
    )


def test_no_diagnostic_without_explicit_activation(monkeypatch):
    monkeypatch.delenv("IBD_LAB_SNAPSHOT_DIAGNOSTIC_RUN", raising=False)
    with pytest.raises(pytest.skip.Exception):
        diagnostic.test_lab_snapshot_diagnostic()


def test_remote_destination_rejected_before_connection(monkeypatch):
    monkeypatch.setenv("IBD_LAB_SNAPSHOT_DIAGNOSTIC_RUN", "yes")
    monkeypatch.setenv("IBD_LAB_AUTHORIZED", "yes")
    monkeypatch.setenv("IBD_DB_SERVER", "IBD_M32_LAB")
    monkeypatch.setenv("IBD_DB_NAME", "contabil_atual")
    monkeypatch.setenv("IBD_DB_DRIVER", "SQL Anywhere 17")
    monkeypatch.setenv("IBD_DB_USER", "synthetic-user")
    monkeypatch.setenv("IBD_DB_PASSWORD", "synthetic-secret")
    monkeypatch.setenv("IBD_DB_HOST", "remote.example")
    connector = MagicMock()
    monkeypatch.setattr(diagnostic, "connect", connector)

    with pytest.raises(pytest.fail.Exception, match="não autorizados"):
        diagnostic.test_lab_snapshot_diagnostic()

    connector.assert_not_called()


def test_categorized_failure_never_prints_odbc_details(monkeypatch, capsys):
    monkeypatch.setenv("IBD_LAB_SNAPSHOT_DIAGNOSTIC_RUN", "yes")
    monkeypatch.setenv("IBD_LAB_AUTHORIZED", "yes")
    monkeypatch.setenv("IBD_DB_SERVER", "IBD_M32_LAB")
    monkeypatch.setenv("IBD_DB_NAME", "contabil_atual")
    monkeypatch.setenv("IBD_DB_DRIVER", "SQL Anywhere 17")
    monkeypatch.setenv("IBD_DB_USER", "synthetic-user")
    monkeypatch.setenv("IBD_DB_PASSWORD", "synthetic-secret")
    monkeypatch.delenv("IBD_DB_HOST", raising=False)
    monkeypatch.setattr(diagnostic, "option_state", lambda _: ("OFF", []))
    monkeypatch.setattr(diagnostic, "snapshot_stages", lambda _: ["B_ATRIBUTO"])

    with pytest.raises(pytest.fail.Exception, match="SNAPSHOT não confirmado"):
        diagnostic.test_lab_snapshot_diagnostic()

    output = capsys.readouterr().out
    assert "disponibilidade_snapshot: OFF" in output
    assert "falha_etapa: B_ATRIBUTO" in output
    assert "synthetic-secret" not in output
