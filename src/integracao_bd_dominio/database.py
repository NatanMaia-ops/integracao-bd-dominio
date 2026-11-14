from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any

from integracao_bd_dominio.config import DatabaseConfig


def build_connection_string(config: DatabaseConfig) -> str:
    connection_string = (
        f"Driver={{{config.driver}}};"
        f"ServerName={config.server};"
        f"DatabaseName={config.database}"
    )
    if config.host is not None:
        connection_string += f";Host={config.host}"
    if config.user is not None:
        connection_string += f";UID={config.user};PWD={config.password}"
    return connection_string


def connect(config: DatabaseConfig, connect_fn: Callable[[str], Any] | None = None):
    """Abre uma conexão ODBC; `connect_fn` permite substituir pyodbc.connect nos testes."""
    if connect_fn is None:
        import pyodbc

        connect_fn = pyodbc.connect

    return connect_fn(build_connection_string(config))


@contextmanager
def open_connection(
    config: DatabaseConfig,
    connect_fn=None,
) -> Generator[Any, None, None]:
    connection = connect(config, connect_fn=connect_fn)

    try:
        yield connection
    finally:
        connection.close()
