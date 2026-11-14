from unittest.mock import MagicMock

import pytest

from integracao_bd_dominio.config import DatabaseConfig
from integracao_bd_dominio.database import connect, open_connection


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
        "Driver={SQL Anywhere 17};ServerName=srvcontabil;DatabaseName=contabil"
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
        host="127.0.0.1",
    )

    connect(config, connect_fn=fake_connect)

    fake_connect.assert_called_once_with(
        "Driver={SQL Anywhere 17};ServerName=IBD_ATUAL;"
        "DatabaseName=contabil_atual;Host=127.0.0.1;"
        "UID=leitor_sintetico;PWD=segredo_sintetico"
    )
