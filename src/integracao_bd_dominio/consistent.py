"""Extração em uma visão SQL Anywhere snapshot, após validação operacional."""

from collections.abc import Callable
from typing import Any

from integracao_bd_dominio.extractor import extract_snapshot


def extract_consistently(
    connection: Any,
    *,
    extract: Callable[[Any], dict] = extract_snapshot,
) -> dict:
    """Configura a sessão antes do primeiro SELECT e encerra-a com rollback.

    Requer uma conexão nova e confirmação externa de suporte a snapshot.
    O rollback encerra a visão de leitura; nenhum dado é modificado.
    """
    try:
        connection.autocommit = False
        cursor = connection.cursor()
        try:
            cursor.execute("SET TEMPORARY OPTION isolation_level = 'snapshot'")
        finally:
            cursor.close()
        return extract(connection)
    finally:
        connection.rollback()
