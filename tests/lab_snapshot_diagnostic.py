"""Diagnóstico opt-in do SNAPSHOT, somente na cópia local autorizada."""

import os

import pyodbc
import pytest
from lab_integration import local_lab_destination_allowed

from integracao_bd_dominio.config import DatabaseConfig
from integracao_bd_dominio.database import connect

ISOLATION_SQL = "SELECT CONNECTION_PROPERTY('isolation_level')"
AVAILABILITY_SQL = "SELECT DB_PROPERTY('SnapshotIsolationState')"


def _scalar(connection, sql):
    cursor = connection.cursor()
    try:
        cursor.execute(sql)
        row = cursor.fetchone()
        return None if row is None else row[0]
    finally:
        cursor.close()


def _snapshot(value):
    return isinstance(value, str) and value.strip().lower() == "snapshot"


def _close(connection, failures, *, rollback):
    if rollback:
        try:
            connection.rollback()
        except Exception:  # noqa: BLE001 - nunca exibir detalhes ODBC
            failures.append("G_ROLLBACK")
    try:
        connection.close()
    except Exception:  # noqa: BLE001 - nunca exibir detalhes ODBC
        failures.append("G_FECHAMENTO")


def option_state(config, *, connect_fn=connect):
    """Lê o estado efetivo em conexão separada, antes da transação de teste."""
    try:
        connection = connect_fn(config)
    except Exception:  # noqa: BLE001 - nunca exibir detalhes ODBC
        return "INDETERMINADO", ["A_ABERTURA"]
    failures = []
    try:
        try:
            value = _scalar(connection, AVAILABILITY_SQL)
        except Exception:  # noqa: BLE001 - nunca exibir detalhes ODBC
            failures.append("C_DISPONIBILIDADE")
            return "INDETERMINADO", failures
        state = value.strip().lower() if isinstance(value, str) else ""
        if state == "on":
            return "ON", failures
        if state == "off":
            return "OFF", failures
        if state in {"in_transition_to_on", "in_transition_to_off"}:
            return "TRANSICAO", failures
        failures.append("C_DISPONIBILIDADE")
        return "INDETERMINADO", failures
    finally:
        _close(connection, failures, rollback=True)


def snapshot_stages(config, *, connect_fn=connect):
    """Executa apenas atributo ODBC, propriedades, SELECT 1 e limpeza."""
    try:
        connection = connect_fn(config)
    except Exception:  # noqa: BLE001 - nunca exibir detalhes ODBC
        return ["A_ABERTURA"]
    failures = []
    stage = "B_ATRIBUTO"
    try:
        try:
            connection.autocommit = False
            connection.set_attr(pyodbc.SQL_ATTR_TXN_ISOLATION, 32)
            stage = "C_PROPRIEDADE_INICIAL"
            first = _scalar(connection, ISOLATION_SQL)
            if not _snapshot(first):
                failures.append("D_ISOLAMENTO_DIFERENTE")
                return failures
            stage = "C_PROPRIEDADE_PRE_LEITURA"
            before = _scalar(connection, ISOLATION_SQL)
            if not _snapshot(before):
                failures.append("D_ISOLAMENTO_DIFERENTE")
                return failures
            stage = "E_SELECT_1"
            if _scalar(connection, "SELECT 1") != 1:
                failures.append("E_SELECT_1")
                return failures
            stage = "F_PROPRIEDADE_FINAL"
            after = _scalar(connection, ISOLATION_SQL)
            if not _snapshot(after):
                failures.append("F_ISOLAMENTO_DIFERENTE")
        except Exception:  # noqa: BLE001 - nunca exibir detalhes ODBC
            failures.append(stage)
    finally:
        _close(connection, failures, rollback=True)
    return failures


def _authorized_config():
    if os.environ.get("IBD_LAB_SNAPSHOT_DIAGNOSTIC_RUN") != "yes":
        pytest.skip("Diagnóstico SNAPSHOT exige ativação explícita.")
    config = DatabaseConfig.from_env()
    if not local_lab_destination_allowed(
        config, authorized=os.environ.get("IBD_LAB_AUTHORIZED") == "yes"
    ):
        pytest.fail("Destino local ou execução não autorizados.", pytrace=False)
    return config


def test_lab_snapshot_diagnostic():
    config = _authorized_config()
    state, availability_failures = option_state(config)
    print(f"disponibilidade_snapshot: {state}")
    failures = availability_failures + snapshot_stages(config)
    if state in {"OFF", "TRANSICAO"}:
        failures.append("C_DISPONIBILIDADE_NAO_ON")
    if failures:
        for code in failures:
            print(f"falha_etapa: {code}")
        pytest.fail("SNAPSHOT não confirmado; consulte as etapas acima.", pytrace=False)
    print("validacao_snapshot: OK")
