"""Extração em uma visão SQL Anywhere snapshot, após validação operacional."""

from collections.abc import Callable
from typing import Any

from integracao_bd_dominio.database import _raise_clean_error
from integracao_bd_dominio.extractor import extract_snapshot

# Atributo e valor específicos do driver SQL Anywhere 17 (SDK, saodbc.h).
SA_SQL_ATTR_TXN_ISOLATION = 1908
SA_SQL_TXN_SNAPSHOT = 0x00000020


def extract_consistently(
    connection: Any,
    *,
    extract: Callable[[Any], dict] = extract_snapshot,
) -> dict:
    """Configura SNAPSHOT via ODBC e encerra a leitura com rollback.

    Requer uma conexão nova e confirmação externa de suporte a snapshot.
    O rollback encerra a visão de leitura; nenhum dado é modificado.
    """

    def verify_isolation():
        cursor = connection.cursor()
        try:
            cursor.execute("SELECT CONNECTION_PROPERTY('isolation_level')")
            row = cursor.fetchone()
            value = row[0] if row else None
        finally:
            cursor.close()
        if not isinstance(value, str) or value.strip().lower() != "snapshot":
            raise RuntimeError("Isolamento SNAPSHOT não confirmado")

    stage = "autocommit"
    failure = None
    rollback_failed = False
    try:
        try:
            connection.autocommit = False
            stage = "atributo ODBC"
            connection.set_attr(
                SA_SQL_ATTR_TXN_ISOLATION,
                SA_SQL_TXN_SNAPSHOT,
            )
            stage = "primeira conferência"
            verify_isolation()
            stage = "segunda conferência"
            verify_isolation()
            stage = "consultas de dados"
            result = extract(connection)
            stage = "terceira conferência"
            verify_isolation()
        except Exception:  # noqa: BLE001 - erro ODBC pode conter credenciais
            failure = f"Extração SNAPSHOT não confirmada (etapa: {stage})"
    finally:
        try:
            connection.rollback()
        except Exception:  # noqa: BLE001 - erro ODBC pode conter credenciais
            rollback_failed = True

    if rollback_failed:
        rollback_message = "Falha ao encerrar transação SNAPSHOT"
        failure = f"{failure}. {rollback_message}" if failure else rollback_message
    if failure:
        _raise_clean_error(failure)
    return result
