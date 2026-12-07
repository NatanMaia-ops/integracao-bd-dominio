"""Diagnóstico opt-in do SNAPSHOT, somente na cópia local autorizada."""

import os

import pytest
from lab_integration import (
    confirm_lab_identity,
    expected_lab_file_confirmed,
    local_lab_destination_allowed,
)

from integracao_bd_dominio.config import DatabaseConfig
from integracao_bd_dominio.consistent import (
    SA_SQL_ATTR_TXN_ISOLATION,
    SA_SQL_TXN_SNAPSHOT,
)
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


def preflight_snapshot(connection):
    """Verifica identidade e disponibilidade e encerra a leitura preliminar."""
    failures = []
    state = "INDETERMINADO"
    stage = "C_IDENTIDADE"
    try:
        confirm_lab_identity(connection)
        stage = "C_DISPONIBILIDADE"
        value = _scalar(connection, AVAILABILITY_SQL)
        normalized = value.strip().lower() if isinstance(value, str) else ""
        state = {
            "on": "ON",
            "off": "OFF",
            "in_transition_to_on": "TRANSICAO",
            "in_transition_to_off": "TRANSICAO",
        }.get(normalized, "INDETERMINADO")
        if state == "INDETERMINADO":
            failures.append(stage)
    except Exception:  # noqa: BLE001 - nunca exibir detalhes ODBC
        failures.append(stage)
    finally:
        try:
            connection.rollback()
        except Exception:  # noqa: BLE001 - nunca exibir detalhes ODBC
            failures.append("G_ROLLBACK")
    return state, failures


def _authorization_failure(config):
    if (
        os.environ.get("IBD_LAB_SNAPSHOT_DIAGNOSTIC_RUN") != "yes"
        or os.environ.get("IBD_LAB_AUTHORIZED") != "yes"
    ):
        return "A_AUTORIZACAO"
    if not isinstance(config, DatabaseConfig) or not local_lab_destination_allowed(
        config, authorized=True
    ):
        return "A_DESTINO"
    if not expected_lab_file_confirmed():
        return "A_ARQUIVO"
    return None


def _open_authorized_connection(config, connect_fn):
    failure = _authorization_failure(config)
    if failure:
        return None, failure
    connector = connect if connect_fn is None else connect_fn
    try:
        return connector(config), None
    except Exception:  # noqa: BLE001 - nunca exibir detalhes ODBC
        return None, "A_ABERTURA"


def option_state(config, *, connect_fn=None):
    """Diagnóstico somente leitura da disponibilidade na cópia autorizada."""
    connection, failure = _open_authorized_connection(config, connect_fn)
    if failure:
        return "INDETERMINADO", [failure]
    failures = []
    try:
        state, failures = preflight_snapshot(connection)
    finally:
        _close(connection, failures, rollback=False)
    return state, failures


def snapshot_stages(config, *, connect_fn=None, report_state=None):
    """Verifica o destino e o estado antes de configurar SNAPSHOT na sessão."""
    connection, failure = _open_authorized_connection(config, connect_fn)
    if failure:
        return [failure]
    failures = []
    stage = "B_ATRIBUTO"
    rollback_snapshot = False
    try:
        state, failures = preflight_snapshot(connection)
        if report_state is not None:
            report_state(state)
        if state != "ON":
            failures.append("C_DISPONIBILIDADE_NAO_ON")
        if failures:
            return failures
        rollback_snapshot = True
        try:
            connection.autocommit = False
            connection.set_attr(SA_SQL_ATTR_TXN_ISOLATION, SA_SQL_TXN_SNAPSHOT)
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
        _close(connection, failures, rollback=rollback_snapshot)
    return failures


def _authorized_config():
    if os.environ.get("IBD_LAB_SNAPSHOT_DIAGNOSTIC_RUN") != "yes":
        pytest.skip("Diagnóstico SNAPSHOT exige ativação explícita.")
    config = DatabaseConfig.from_env()
    failure = _authorization_failure(config)
    if failure == "A_ARQUIVO":
        pytest.fail("Arquivo físico autorizado não confirmado.", pytrace=False)
    if failure:
        pytest.fail("Destino local ou execução não autorizados.", pytrace=False)
    return config


def test_lab_snapshot_diagnostic():
    config = _authorized_config()
    failures = snapshot_stages(
        config, report_state=lambda state: print(f"disponibilidade_snapshot: {state}")
    )
    if failures:
        for code in failures:
            print(f"falha_etapa: {code}")
        pytest.fail("SNAPSHOT não confirmado; consulte as etapas acima.", pytrace=False)
    print("validacao_snapshot: OK")
