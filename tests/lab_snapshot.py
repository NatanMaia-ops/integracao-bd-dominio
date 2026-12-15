"""Teste opt-in do isolamento SNAPSHOT no laboratório local, sem dados pessoais."""

import os

import pytest
from lab_integration import local_lab_destination_allowed, require_expected_lab_file
from lab_snapshot_diagnostic import (
    SA_SQL_ATTR_TXN_ISOLATION,
    SA_SQL_TXN_SNAPSHOT,
    preflight_snapshot,
)

from integracao_bd_dominio.config import DatabaseConfig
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


def _read_isolation(connection):
    cursor = connection.cursor()
    try:
        cursor.execute("SELECT CONNECTION_PROPERTY('isolation_level')")
        row = cursor.fetchone()
        return None if row is None or not isinstance(row[0], str) else row[0].strip().lower()
    finally:
        cursor.close()


def _probe_legacy_snapshot(connection):
    """Diagnóstico legado isolado: não utilizado no fluxo operacional."""
    try:
        connection.set_attr(SA_SQL_ATTR_TXN_ISOLATION, SA_SQL_TXN_SNAPSHOT)
        if _read_isolation(connection) != "snapshot":
            raise RuntimeError("Isolamento SNAPSHOT não confirmado após set_attr")
        if _read_isolation(connection) != "snapshot":
            raise RuntimeError("Isolamento SNAPSHOT não confirmado antes da leitura")
        result = _select_one(connection)
        if _read_isolation(connection) != "snapshot":
            raise RuntimeError("Isolamento SNAPSHOT não confirmado após a leitura")
        return result
    finally:
        connection.rollback()


def test_authorized_local_snapshot_isolation():
    if os.environ.get("IBD_LAB_SNAPSHOT_RUN") != "yes":
        pytest.skip("Teste SNAPSHOT exige ativação explícita.")

    config = DatabaseConfig.from_env()
    if not local_lab_destination_allowed(
        config, authorized=os.environ.get("IBD_LAB_AUTHORIZED") == "yes"
    ):
        pytest.fail("Destino local ou execução não autorizados.", pytrace=False)
    require_expected_lab_file()

    result = None
    try:
        with open_connection(config) as connection:
            state, failures = preflight_snapshot(connection)
            if state == "ON" and not failures:
                result = _probe_legacy_snapshot(connection)
    except Exception:  # noqa: BLE001 - mensagens ODBC podem conter segredos
        result = None

    if result != 1:
        pytest.fail("SNAPSHOT não comprovado no laboratório local.", pytrace=False)
    print("validacao_snapshot: OK")
