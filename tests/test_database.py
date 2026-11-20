from dataclasses import replace
from traceback import format_exception
from unittest.mock import MagicMock

import pytest

from integracao_bd_dominio.config import DatabaseConfig, RemoteDatabaseConfig
from integracao_bd_dominio.database import (
    connect,
    open_connection,
)


def make_config():
    return DatabaseConfig(
        server="srvcontabil",
        database="contabil",
        driver="SQL Anywhere 17",
    )


def test_connect_calls_connector_with_config_parameters():
    fake_connect = MagicMock()

    connect(make_config(), connect_fn=fake_connect)

    fake_connect.assert_called_once_with(
        "Driver={SQL Anywhere 17};ServerName=srvcontabil;DatabaseName=contabil;"
        "LINKS=SharedMemory;ASTART=NO"
    )


def test_connect_returns_connection_from_connector():
    fake_connection = object()
    fake_connect = MagicMock(return_value=fake_connection)

    assert connect(make_config(), connect_fn=fake_connect) is fake_connection


def test_connect_does_not_send_credentials():
    fake_connect = MagicMock()

    connect(make_config(), connect_fn=fake_connect)

    connection_string = fake_connect.call_args.args[0].upper()
    assert "UID" not in connection_string
    assert "PWD" not in connection_string


def test_open_connection_closes_connection():
    fake_connection = MagicMock()
    fake_connect = MagicMock(return_value=fake_connection)

    config = DatabaseConfig(
        server="srvcontabil",
        database="contabil",
        driver="SQL Anywhere 17",
    )

    with open_connection(config, connect_fn=fake_connect) as connection:
        assert connection is fake_connection

        fake_connection.close.assert_not_called()

    fake_connection.close.assert_called_once()


def test_open_connection_closes_connection_on_error():
    fake_connection = MagicMock()
    fake_connect = MagicMock(return_value=fake_connection)

    config = DatabaseConfig(
        server="srvcontabil",
        database="contabil",
        driver="SQL Anywhere 17",
    )

    with (
        pytest.raises(RuntimeError),
        open_connection(config, connect_fn=fake_connect),
    ):
        raise RuntimeError("Erro simulado")

    fake_connection.close.assert_called_once()


def test_connect_uses_optional_lab_authentication():
    fake_connect = MagicMock()
    config = DatabaseConfig(
        server="IBD_ATUAL",
        database="contabil_atual",
        driver="SQL Anywhere 17",
        user="leitor_sintetico",
        password="segredo_sintetico",
    )

    connect(config, connect_fn=fake_connect)

    fake_connect.assert_called_once_with(
        "Driver={SQL Anywhere 17};ServerName=IBD_ATUAL;"
        "DatabaseName=contabil_atual;UID=leitor_sintetico;PWD=segredo_sintetico;"
        "LINKS=SharedMemory;ASTART=NO"
    )


def test_unicode_and_internal_spaces_are_preserved_in_credentials():
    connector = MagicMock()
    config = replace(make_config(), user="Leitora São", password="senhá forte-🔐")
    connect(config, connect_fn=connector)
    assert ";UID=Leitora São;PWD=senhá forte-🔐;" in connector.call_args.args[0]


@pytest.mark.parametrize(
    "field,value",
    [
        ("server", "lab;ASTART=YES"),
        ("database", "outro;DBF=arquivo.db"),
        ("driver", "SQL Anywhere 17};DSN=outro"),
        ("user", "user;UID=outro"),
        ("password", "synthetic;LINKS=TCPIP"),
        ("password", "{synthetic}"),
        ("password", "synthetic}"),
        ("password", '"synthetic"'),
        ("password", "synthetic\x00"),
        ("password", "synthetic\n"),
        ("password", "synthetic\u202e"),
        ("password", " synthetic"),
        ("password", " "),
    ],
)
def test_unsafe_attributes_fail_before_connector(field, value):
    connector = MagicMock()
    with pytest.raises(ValueError):
        config = replace(make_config(), user="reader", password="synthetic")
        connect(replace(config, **{field: value}), connect_fn=connector)
    connector.assert_not_called()


@pytest.mark.parametrize(
    "host",
    [
        "host-a,host-b",
        "host:2638",
        "host;ASTART=YES",
        "host)",
        "127.1",
        "0x7f000001",
        "127.0.000.1",
        "host/",
        "host\n",
    ],
)
def test_remote_host_must_be_one_unambiguous_name_or_address(host):
    database = replace(make_config(), user="reader", password="synthetic", host=host)
    with pytest.raises(ValueError, match="Host ODBC inválido"):
        RemoteDatabaseConfig(database, 2638)


@pytest.mark.parametrize("port", [0, -1, 65536, True, "2638"])
def test_invalid_remote_port_is_rejected(port):
    database = replace(
        make_config(), user="reader", password="synthetic", host="lab.example"
    )
    with pytest.raises(ValueError, match="Porta ODBC inválida"):
        RemoteDatabaseConfig(database, port)


def test_local_connector_cannot_use_remote_destination():
    database = replace(
        make_config(), user="reader", password="synthetic", host="192.0.2.10"
    )
    connector = MagicMock()
    with pytest.raises(ValueError, match="SharedMemory"):
        connect(database, connect_fn=connector)
    connector.assert_not_called()


@pytest.mark.parametrize("name", ["SQLCONNECT", "SqlConnect"])
def test_shared_memory_rejects_inherited_sqlconnect_before_connector(monkeypatch, name):
    monkeypatch.setenv(name, "UID=fixture-sqlconnect")
    connector = MagicMock()
    with pytest.raises(ValueError, match="SQLCONNECT") as error:
        connect(make_config(), connect_fn=connector)
    assert "fixture-sqlconnect" not in str(error.value)
    connector.assert_not_called()


@pytest.mark.parametrize("phase", ["abertura", "fechamento"])
def test_driver_errors_do_not_expose_diagnostics(phase, capsys):
    secret = "PWD=segredo_sintetico;Host=destino_ficticio"
    connection = MagicMock()
    connector = MagicMock(return_value=connection)
    failing_call = connector if phase == "abertura" else connection.close
    failing_call.side_effect = RuntimeError(secret)
    with (
        pytest.raises(RuntimeError, match=phase) as error,
        open_connection(make_config(), connect_fn=connector),
    ):
        pass
    output = capsys.readouterr()
    diagnostic = "".join(format_exception(error.value)) + output.err + output.out
    assert "segredo_sintetico" not in diagnostic
    assert "destino_ficticio" not in diagnostic
    assert error.value.__context__ is None


def test_query_and_close_failures_discard_both_diagnostic_chains(capsys):
    connection = MagicMock()
    cursor = connection.cursor.return_value
    cursor.execute.side_effect = RuntimeError("CANARIO_CONSULTA")
    connection.close.side_effect = RuntimeError("CANARIO_FECHAMENTO")
    with (
        pytest.raises(RuntimeError, match="operação e no fechamento") as error,
        open_connection(make_config(), connect_fn=lambda _: connection),
    ):
        connection.cursor().execute("SELECT 1")
    output = capsys.readouterr()
    assert (
        "CANARIO_"
        not in "".join(format_exception(error.value)) + output.out + output.err
    )
    assert error.value.__context__ is None
    assert error.value.__cause__ is None
    connection.close.assert_called_once()
