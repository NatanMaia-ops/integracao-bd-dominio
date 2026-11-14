"""Extração em uma visão SQL Anywhere snapshot, após validação operacional."""

from collections.abc import Callable
from typing import Any

from integracao_bd_dominio.extractor import extract_snapshot


def extract_consistently(
    connection: Any,
    *,
    extract: Callable[[Any], dict] = extract_snapshot,
) -> dict:
    """Configura SNAPSHOT via ODBC e encerra a leitura com rollback.

    Requer uma conexão nova e confirmação externa de suporte a snapshot.
    O rollback encerra a visão de leitura; nenhum dado é modificado.
    """
    import pyodbc

    def verify_isolation():
        cursor = connection.cursor()
        try:
            cursor.execute("SELECT CONNECTION_PROPERTY('isolation_level')")
            value = cursor.fetchone()[0]
        finally:
            cursor.close()
        if not isinstance(value, str) or value.strip().lower() != "snapshot":
            raise RuntimeError("Isolamento SNAPSHOT não confirmado")

    try:
        try:
            connection.autocommit = False
            connection.set_attr(pyodbc.SQL_ATTR_TXN_ISOLATION, 32)
            verify_isolation()  # Após configurar o atributo ODBC.
            verify_isolation()  # Imediatamente antes da primeira consulta de dados.
            result = extract(connection)
            verify_isolation()  # Após todas as consultas, na mesma conexão.
            return result
        except Exception:  # noqa: BLE001 - erro ODBC pode conter credenciais
            raise RuntimeError("Extração SNAPSHOT não confirmada") from None
    finally:
        try:
            connection.rollback()
        except Exception:  # noqa: BLE001 - erro ODBC pode conter credenciais
            raise RuntimeError("Falha ao encerrar transação SNAPSHOT") from None
