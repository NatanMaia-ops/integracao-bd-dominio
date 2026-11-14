"""Validação simulada do isolamento ODBC, sem conexão ao banco."""

from unittest.mock import MagicMock, call

import pyodbc
import pytest

from integracao_bd_dominio.consistent import extract_consistently


def connection_with_isolation(value="snapshot"):
    connection = MagicMock()
    connection.cursor.return_value.fetchone.return_value = (value,)
    return connection


def test_odbc_attribute_and_three_checks_on_same_connection():
    connection = connection_with_isolation()
    extract = MagicMock(return_value={"ok": True})

    assert extract_consistently(connection, extract=extract) == {"ok": True}

    connection.set_attr.assert_called_once_with(pyodbc.SQL_ATTR_TXN_ISOLATION, 32)
    assert connection.autocommit is False
    assert (
        connection.cursor.return_value.execute.call_args_list
        == [call("SELECT CONNECTION_PROPERTY('isolation_level')")] * 3
    )
    assert connection.cursor.return_value.close.call_count == 3
    extract.assert_called_once_with(connection)
    connection.rollback.assert_called_once()


@pytest.mark.parametrize("value", [None, "read committed", "statement-snapshot", 32])
def test_unexpected_isolation_fails_without_extraction(value):
    connection = connection_with_isolation(value)
    extract = MagicMock()

    with pytest.raises(RuntimeError, match="Extração SNAPSHOT não confirmada"):
        extract_consistently(connection, extract=extract)

    extract.assert_not_called()
    connection.rollback.assert_called_once()


@pytest.mark.parametrize("operation", ["set_attr", "execute", "fetchone"])
def test_odbc_failure_is_masked_and_rolled_back(operation):
    connection = connection_with_isolation()
    target = (
        connection.set_attr
        if operation == "set_attr"
        else getattr(connection.cursor.return_value, operation)
    )
    target.side_effect = RuntimeError("PWD=synthetic-secret")

    with pytest.raises(RuntimeError) as error:
        extract_consistently(connection, extract=MagicMock())

    assert "synthetic-secret" not in str(error.value)
    assert error.value.__cause__ is None
    connection.rollback.assert_called_once()


def test_isolation_changes_after_extraction():
    connection = connection_with_isolation()
    connection.cursor.return_value.fetchone.side_effect = [
        ("snapshot",),
        ("snapshot",),
        ("read committed",),
    ]

    with pytest.raises(RuntimeError, match="Extração SNAPSHOT não confirmada"):
        extract_consistently(connection, extract=lambda _: {"ok": True})

    connection.rollback.assert_called_once()


def test_extraction_failure_still_rolls_back():
    connection = connection_with_isolation()

    with pytest.raises(RuntimeError, match="Extração SNAPSHOT não confirmada"):
        extract_consistently(
            connection,
            extract=MagicMock(side_effect=RuntimeError("UID=synthetic-user")),
        )

    connection.rollback.assert_called_once()


def test_rollback_failure_has_no_odbc_details():
    connection = connection_with_isolation()
    connection.rollback.side_effect = RuntimeError("PWD=synthetic-secret")

    with pytest.raises(
        RuntimeError, match="Falha ao encerrar transação SNAPSHOT"
    ) as error:
        extract_consistently(connection, extract=lambda _: {})

    assert "synthetic-secret" not in str(error.value)
    assert error.value.__cause__ is None
