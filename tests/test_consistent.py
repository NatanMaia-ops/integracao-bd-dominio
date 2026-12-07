"""Validação simulada do isolamento ODBC, sem conexão ao banco."""

from contextlib import nullcontext
from traceback import format_exception
from unittest.mock import MagicMock, PropertyMock, call

import pyodbc
import pytest

from integracao_bd_dominio import sync
from integracao_bd_dominio.config import DatabaseConfig
from integracao_bd_dominio.consistent import extract_consistently
from integracao_bd_dominio.database import open_connection


def connection_with_isolation(value="snapshot"):
    connection = MagicMock()
    connection.cursor.return_value.fetchone.return_value = (value,)
    return connection


def test_sap_odbc_attribute_and_three_checks_on_same_connection():
    connection = connection_with_isolation("Snapshot")
    extract = MagicMock(return_value={"ok": True})

    assert extract_consistently(connection, extract=extract) == {"ok": True}

    connection.set_attr.assert_called_once_with(1908, 32)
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
    target.side_effect = pyodbc.Error("HY024", "PWD=synthetic-secret")
    extract = MagicMock()

    with pytest.raises(RuntimeError) as error:
        extract_consistently(connection, extract=extract)

    assert "synthetic-secret" not in str(error.value)
    assert error.value.__cause__ is None
    assert error.value.__context__ is None
    connection.set_attr.assert_called_once_with(1908, 32)
    extract.assert_not_called()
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
    assert error.value.__context__ is None


@pytest.mark.parametrize("operation", ["autocommit", "cursor", "cursor.close"])
def test_setup_and_cursor_failures_abort_before_data(operation):
    connection = connection_with_isolation()
    error = RuntimeError("PWD=synthetic-secret")
    if operation == "autocommit":
        type(connection).autocommit = PropertyMock(side_effect=error)
    elif operation == "cursor":
        connection.cursor.side_effect = error
    else:
        connection.cursor.return_value.close.side_effect = error
    extract = MagicMock()

    with pytest.raises(
        RuntimeError, match="Extração SNAPSHOT não confirmada"
    ) as raised:
        extract_consistently(connection, extract=extract)

    extract.assert_not_called()
    if operation == "autocommit":
        connection.set_attr.assert_not_called()
    connection.rollback.assert_called_once()
    assert raised.value.__context__ is None
    assert "synthetic-secret" not in "".join(format_exception(raised.value))


def test_second_isolation_check_prevents_extraction():
    connection = connection_with_isolation()
    connection.cursor.return_value.fetchone.side_effect = [
        ("snapshot",),
        ("read committed",),
    ]
    extract = MagicMock()
    with pytest.raises(RuntimeError, match="segunda conferência"):
        extract_consistently(connection, extract=extract)
    extract.assert_not_called()
    assert connection.cursor.return_value.close.call_count == 2
    connection.rollback.assert_called_once()


def test_extraction_and_rollback_failures_keep_safe_diagnostics():
    connection = connection_with_isolation()
    connection.rollback.side_effect = RuntimeError("PWD=synthetic-secret")
    extract = MagicMock(side_effect=RuntimeError("UID=synthetic-user"))

    with pytest.raises(
        RuntimeError, match="consultas de dados.*Falha ao encerrar transação"
    ) as raised:
        extract_consistently(connection, extract=extract)

    assert raised.value.__context__ is None
    assert raised.value.__cause__ is None
    assert "synthetic-" not in "".join(format_exception(raised.value))


@pytest.mark.parametrize("failure", ["final", "rollback", "close", "all"])
def test_failed_session_never_reaches_snapshot_publication(monkeypatch, failure, tmp_path):
    connection = connection_with_isolation()
    if failure in {"final", "all"}:
        connection.cursor.return_value.fetchone.side_effect = [
            ("snapshot",),
            ("snapshot",),
            ("read committed",),
        ]
    if failure in {"rollback", "all"}:
        connection.rollback.side_effect = RuntimeError("PWD=synthetic-secret")
    if failure in {"close", "all"}:
        connection.close.side_effect = RuntimeError("UID=synthetic-user")
    transport = MagicMock()
    publish = MagicMock()
    status = MagicMock()
    output = tmp_path
    monkeypatch.setattr(sync, "_private_directory", lambda _: output)
    monkeypatch.setattr(sync, "exclusive_run", lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(sync, "_sender_status", lambda _: None)
    monkeypatch.setattr(sync, "_status", status)
    monkeypatch.setattr(sync, "_publish_and_send", publish)
    config = DatabaseConfig("synthetic-server", "synthetic-db", "SQL Anywhere 17")

    with pytest.raises(RuntimeError) as raised:
        sync.run_daily_sender(
            lambda: open_connection(config, connect_fn=lambda _: connection),
            transport,
            output,
            extract=lambda conn: extract_consistently(
                conn, extract=lambda _: {"synthetic": True}
            ),
        )

    publish.assert_not_called()
    transport.send.assert_not_called()
    status.assert_called_once_with(output, "sender", "failed")
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()
    assert raised.value.__context__ is None
    assert raised.value.__cause__ is None
    assert "synthetic-" not in "".join(format_exception(raised.value))
