"""Teste opt-in do isolamento SNAPSHOT no laboratório local, sem dados pessoais."""

import os

import pytest
from lab_integration import local_lab_destination_allowed

from integracao_bd_dominio.config import DatabaseConfig
from integracao_bd_dominio.consistent import extract_consistently
from integracao_bd_dominio.database import open_connection


def _select_one(connection):
    cursor = connection.cursor()
    try:
        cursor.execute("SELECT 1")
        result = cursor.fetchone()
        if result is None or result[0] != 1:
            raise RuntimeError("SELECT de controle não confirmado")
        return 1
    finally:
        cursor.close()


def test_authorized_local_snapshot_isolation():
    if os.environ.get("IBD_LAB_SNAPSHOT_RUN") != "yes":
        pytest.skip("Teste SNAPSHOT exige ativação explícita.")

    config = DatabaseConfig.from_env()
    if not local_lab_destination_allowed(
        config, authorized=os.environ.get("IBD_LAB_AUTHORIZED") == "yes"
    ):
        pytest.fail("Destino local ou execução não autorizados.", pytrace=False)

    try:
        with open_connection(config) as connection:
            result = extract_consistently(connection, extract=_select_one)
    except Exception:  # noqa: BLE001 - mensagens ODBC podem conter segredos
        pytest.fail("SNAPSHOT não comprovado no laboratório local.", pytrace=False)

    assert result == 1
    print("validacao_snapshot: OK")
