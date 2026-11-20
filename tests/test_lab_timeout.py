"""Expiração e watchdog verificados sem abrir conexões reais."""

import ctypes
import importlib.util
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pyodbc
import pytest

from integracao_bd_dominio.config import DatabaseConfig

spec = importlib.util.spec_from_file_location(
    "lab_timeout", Path(__file__).with_name("lab_timeout.py")
)
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)
SENSITIVE = "synthetic-secret-not-for-output"


@pytest.fixture(autouse=True)
def mock_odbc(monkeypatch):
    backend = SimpleNamespace(
        Error=pyodbc.Error,
        drivers=MagicMock(return_value=["SQL Anywhere 17"]),
        connect=MagicMock(side_effect=AssertionError("Conexão real proibida")),
        pooling=True,
    )
    monkeypatch.setattr(lab, "_load_pyodbc", lambda: backend)
    return backend


def config(**changes):
    values = {
        "server": "IBD_M32_LAB",
        "database": "contabil_atual",
        "driver": "SQL Anywhere 17",
        "user": "synthetic-user",
        "password": SENSITIVE,
    }
    values.update(changes)
    return DatabaseConfig(**values)


@pytest.fixture
def resources(monkeypatch):
    connection = MagicMock()
    cursor = connection.cursor.return_value
    cursor.hstmt = ctypes.c_void_p(123)
    cursor.fetchone.return_value = (
        "IBD_M32_LAB",
        "contabil_atual",
        str(lab.EXPECTED_FILE),
    )
    cursor.execute.side_effect = [cursor, pyodbc.Error("HYT00", SENSITIVE)]
    api = MagicMock()
    api.SQLSetStmtAttr.return_value = 0

    def get_attr(handle, attr, value, size, length):
        ctypes.cast(value, ctypes.POINTER(ctypes.c_size_t)).contents.value = 15
        return 0

    api.SQLGetStmtAttr.side_effect = get_attr
    monkeypatch.setattr(lab, "_load_timeout_api", lambda: api)
    return connection, cursor, api


def diagnose(resources, *, elapsed=15.2, **changes):
    connection, _, _ = resources
    arguments = {
        "authorized": True,
        "expiration_authorized": True,
        "connect_fn": MagicMock(return_value=connection),
        "clock": MagicMock(side_effect=[100, 100 + elapsed]),
    }
    arguments.update(changes)
    return lab.diagnose_timeout(config(), **arguments)


def test_timeout_probe_rejects_sqlconnect_before_driver(
    resources, monkeypatch, mock_odbc
):
    monkeypatch.setenv("SQLCONNECT", "UID=fixture-sqlconnect")
    connect = MagicMock()
    result = diagnose(resources, connect_fn=connect)
    assert ("B1", "FALHA") in result["stages"]
    mock_odbc.drivers.assert_not_called()
    connect.assert_not_called()


def test_timeout_confirmed_with_readback_and_only_identity_and_wait(resources, capsys):
    result = diagnose(resources)
    connection, cursor, api = resources
    assert lab.approved(result)
    assert result["elapsed"] == pytest.approx(15.2)
    assert cursor.execute.call_args_list[1].args == (lab.WAIT_SQL,)
    assert cursor.execute.call_count == 2
    assert "PROPERTY" in cursor.execute.call_args_list[0].args[0]
    assert "FROM" not in lab.WAIT_SQL and "SET " not in lab.WAIT_SQL
    assert api.SQLSetStmtAttr.call_args.args[1] == 0
    assert api.SQLSetStmtAttr.call_args.args[2].value == 15
    assert api.SQLGetStmtAttr.call_count == 3
    cursor.close.assert_called_once()
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()
    assert SENSITIVE not in repr(result) + capsys.readouterr().out


@pytest.mark.parametrize("elapsed", [14, 25])
def test_elapsed_approval_boundaries(resources, elapsed):
    assert lab.approved(diagnose(resources, elapsed=elapsed))


@pytest.mark.parametrize("elapsed", [0, 13.9, 25.1, 30, float("inf"), float("nan")])
def test_timeout_state_outside_window_is_not_proof(resources, elapsed):
    result = diagnose(resources, elapsed=elapsed)
    assert ("T", "FALHA") in result["stages"]
    assert not result["odbc_timeout"]
    assert not lab.approved(result)


def test_normal_completion_is_failure(resources):
    resources[1].execute.side_effect = [resources[1], resources[1]]
    result = diagnose(resources, elapsed=30.656)
    assert ("T", "FALHA") in result["stages"]
    assert ("R", "OK") in result["stages"]
    assert result["outcome"] == "concluida_sem_timeout"
    assert not result["odbc_timeout"]
    assert resources[2].SQLGetStmtAttr.call_count == 3
    resources[0].rollback.assert_called_once()
    resources[0].close.assert_called_once()


@pytest.mark.parametrize(
    "error,elapsed,expected",
    [
        (None, 30.656, "concluida_sem_timeout"),
        (pyodbc.Error("HYT00", SENSITIVE), 15.2, "timeout_odbc"),
        (pyodbc.Error("57W01", SENSITIVE), 15.2, "timeout_servidor_reportado"),
        (pyodbc.Error("57W01", SENSITIVE), 1, "tempo_incompativel"),
        (pyodbc.Error("HYT00", SENSITIVE), 30.656, "tempo_incompativel"),
        (pyodbc.Error("HY008", SENSITIVE), 15.2, "cancelamento_nao_confirmado"),
        (pyodbc.Error("HYT01", SENSITIVE), 15.2, "timeout_conexao"),
        (pyodbc.Error("42000", SENSITIVE), 15.2, "erro_consulta"),
        (pyodbc.Error("HY000", "57W01 -1043 " + SENSITIVE), 15.2, "erro_consulta"),
        (RuntimeError("HYT00", SENSITIVE), 15.2, "erro_consulta"),
    ],
)
def test_diagnostic_categories_are_separate_without_inspecting_error_messages(
    error, elapsed, expected
):
    assert lab.classify_wait(error, elapsed) == expected


def test_server_timeout_never_approves_odbc_probe_or_authorizes_catalog(resources):
    resources[1].execute.side_effect = [resources[1], pyodbc.Error("57W01", SENSITIVE)]
    result = diagnose(resources)
    assert result["outcome"] == "timeout_servidor_reportado"
    assert not result["odbc_timeout"] and not lab.approved(result)
    assert ("R", "OK") in result["stages"]
    assert resources[1].execute.call_count == 2
    assert all(
        "SET " not in call.args[0] and "PUBLIC" not in call.args[0]
        for call in resources[1].execute.call_args_list
    )
    assert SENSITIVE not in repr(result)


def test_native_attribute_calls_use_the_handle_that_executes_wait(resources):
    cursor, api = resources[1:]
    recorded_handles = []

    def execute(sql):
        recorded_handles.append(cursor.hstmt.value)
        if sql == lab.WAIT_SQL:
            raise pyodbc.Error("HYT00", SENSITIVE)
        return cursor

    cursor.execute.side_effect = execute
    result = diagnose(resources)
    assert lab.approved(result)
    assert recorded_handles == [123, 123]
    assert all(call.args[0].value == 123 for call in api.SQLSetStmtAttr.call_args_list)
    assert all(call.args[0].value == 123 for call in api.SQLGetStmtAttr.call_args_list)


def test_handle_changed_during_execution_fails_final_verification(resources):
    cursor = resources[1]

    def execute(sql):
        if sql == lab.WAIT_SQL:
            cursor.hstmt = ctypes.c_void_p(456)
            raise pyodbc.Error("HYT00", SENSITIVE)
        return cursor

    cursor.execute.side_effect = execute
    result = diagnose(resources)
    assert ("R", "FALHA") in result["stages"] and not lab.approved(result)
    resources[0].rollback.assert_called_once()
    resources[0].close.assert_called_once()


@pytest.mark.parametrize("state", ["HY008", "HYT01", "42000", "08S01", "HY000"])
def test_unrelated_errors_never_confirm_expiration(resources, state):
    resources[1].execute.side_effect = [resources[1], pyodbc.Error(state, SENSITIVE)]
    result = diagnose(resources)
    assert not result["odbc_timeout"] and not lab.approved(result)
    assert ("T", "FALHA") in result["stages"]
    assert SENSITIVE not in repr(result)


@pytest.mark.parametrize("method,code", [("rollback", "G"), ("close", "H")])
def test_cleanup_failure_rejects_approval_and_attempts_both(resources, method, code):
    getattr(resources[0], method).side_effect = RuntimeError(SENSITIVE)
    result = diagnose(resources)
    assert (code, "FALHA") in result["stages"]
    assert result["odbc_timeout"] and not lab.approved(result)
    resources[0].rollback.assert_called_once()
    resources[0].close.assert_called_once()
    assert SENSITIVE not in repr(result)


def test_cursor_close_failure_still_rolls_back_and_closes_connection(resources):
    resources[1].close.side_effect = RuntimeError(SENSITIVE)
    result = diagnose(resources)
    assert ("J", "FALHA") in result["stages"] and not lab.approved(result)
    resources[0].rollback.assert_called_once()
    resources[0].close.assert_called_once()


def test_unsupported_timeout_fails_before_queries(resources):
    resources[2].SQLSetStmtAttr.return_value = -1
    result = diagnose(resources)
    assert ("B4", "FALHA") in result["stages"]
    resources[1].execute.assert_not_called()
    resources[0].rollback.assert_called_once()
    resources[0].close.assert_called_once()


def test_connection_failure_is_sanitized(resources):
    connect = MagicMock(side_effect=pyodbc.Error("08001", SENSITIVE))
    result = diagnose(resources, connect_fn=connect)
    assert ("B2d", "FALHA") in result["stages"]
    assert SENSITIVE not in repr(result)
    resources[0].cursor.assert_not_called()


def test_shared_memory_no_autostart_and_login_timeout(resources):
    connect = MagicMock(return_value=resources[0])
    diagnose(resources, connect_fn=connect)
    args, kwargs = connect.call_args
    assert args[0].endswith(";LINKS=SharedMemory;ASTART=NO")
    assert "Host=" not in args[0]
    assert kwargs == {"autocommit": False, "timeout": 5}


def test_non_odbc_error_cannot_claim_timeout(resources):
    resources[1].execute.side_effect = [resources[1], RuntimeError("HYT00", SENSITIVE)]
    result = diagnose(resources)
    assert ("T", "FALHA") in result["stages"]
    assert not result["odbc_timeout"]


def test_failed_final_readback_is_not_approved(resources):
    api = resources[2]
    get = api.SQLGetStmtAttr.side_effect
    api.SQLGetStmtAttr.side_effect = lambda *args: (
        -1 if api.SQLGetStmtAttr.call_count == 3 else get(*args)
    )
    result = diagnose(resources)
    assert ("R", "FALHA") in result["stages"]
    assert not lab.approved(result)


@pytest.mark.parametrize(
    "changes",
    [
        {"server": "another-server"},
        {"database": "another-database"},
        {"host": "127.0.0.1"},
        {"host": "false"},
        {"password": "synthetic;HOST=external"},
    ],
)
def test_destination_guards_before_connection(changes):
    connect = MagicMock()
    result = lab.diagnose_timeout(
        config(**changes),
        authorized=True,
        expiration_authorized=True,
        connect_fn=connect,
    )
    assert result["stages"] == [("A", "FALHA")]
    connect.assert_not_called()


@pytest.mark.parametrize(
    "authorized,expiration_authorized", [(False, True), (True, False)]
)
def test_specific_authorization_required(authorized, expiration_authorized):
    connect = MagicMock()
    result = lab.diagnose_timeout(
        config(),
        authorized=authorized,
        expiration_authorized=expiration_authorized,
        connect_fn=connect,
    )
    assert result["stages"] == [("A", "FALHA")]
    connect.assert_not_called()


def test_real_backend_is_rejected_outside_windows_before_connect(
    monkeypatch, mock_odbc
):
    connect = MagicMock()
    monkeypatch.setattr(lab, "os", SimpleNamespace(name="posix"))
    monkeypatch.setattr(mock_odbc, "connect", connect)
    result = lab.diagnose_timeout(config(), authorized=True, expiration_authorized=True)
    assert result["stages"] == [("A", "FALHA")]
    connect.assert_not_called()


@pytest.mark.parametrize(
    "identity,code",
    [
        (("wrong", "contabil_atual", str(lab.EXPECTED_FILE)), "C"),
        (("IBD_M32_LAB", "wrong", str(lab.EXPECTED_FILE)), "C"),
        (("IBD_M32_LAB", "contabil_atual", r"C:\another\contabil.db"), "D"),
    ],
)
def test_identity_guards_before_synthetic_wait(resources, identity, code):
    resources[1].fetchone.return_value = identity
    result = diagnose(resources)
    assert (code, "FALHA") in result["stages"]
    assert resources[1].execute.call_count == 1
    resources[0].rollback.assert_called_once()
    resources[0].close.assert_called_once()


def environment():
    return {
        "IBD_LAB_AUTHORIZED": "yes",
        "IBD_LAB_TIMEOUT_EXPIRATION_RUN": "yes",
        "IBD_DB_PASSWORD": SENSITIVE,
    }


def test_parent_supervises_worker_without_secrets_in_command(resources):
    worker_result = diagnose(resources)
    run = MagicMock(
        return_value=subprocess.CompletedProcess([], 0, json.dumps(worker_result), "")
    )
    result = lab.run_isolated(environment=environment(), run_fn=run)
    assert lab.approved(result) and ("P", "OK") in result["stages"]
    args, kwargs = run.call_args
    assert args[0][-1] == "--worker"
    assert SENSITIVE not in repr(args)
    assert kwargs["timeout"] == 45 > lab.QUERY_TIMEOUT_SECONDS
    assert kwargs["input"] == kwargs["env"]["IBD_LAB_CHILD_CHALLENGE"] + "\n"
    assert kwargs["env"]["IBD_LAB_PARENT_PID"].isdecimal()
    assert kwargs["capture_output"] and not kwargs["check"]
    assert {key: kwargs["env"][key] for key in environment()} == environment()


def test_external_limit_is_failure_even_with_partial_success_output(resources):
    run = MagicMock(
        side_effect=subprocess.TimeoutExpired(
            "worker", 45, output=json.dumps(diagnose(resources)), stderr=SENSITIVE
        )
    )
    result = lab.run_isolated(environment=environment(), run_fn=run)
    assert result["stages"] == [("X", "FALHA")]
    assert result["outcome"] == "limite_externo"
    assert not result["odbc_timeout"] and not lab.approved(result)
    assert SENSITIVE not in repr(result)


@pytest.mark.parametrize(
    "key", ["IBD_LAB_AUTHORIZED", "IBD_LAB_TIMEOUT_EXPIRATION_RUN"]
)
def test_parent_does_not_spawn_without_both_authorizations(key):
    env = environment()
    del env[key]
    run = MagicMock()
    assert lab.run_isolated(environment=env, run_fn=run)["stages"] == [("A", "FALHA")]
    run.assert_not_called()


@pytest.mark.parametrize("returncode,payload", [(1, SENSITIVE), (2, "{}"), (0, "[]")])
def test_worker_crash_or_bad_protocol_is_safely_rejected(returncode, payload):
    run = MagicMock(
        return_value=subprocess.CompletedProcess([], returncode, payload, SENSITIVE)
    )
    result = lab.run_isolated(environment=environment(), run_fn=run)
    assert result["stages"] == [("P", "FALHA")]
    assert not lab.approved(result) and SENSITIVE not in repr(result)


def test_exit_status_disagreement_rejects_even_valid_success(resources):
    run = MagicMock(
        return_value=subprocess.CompletedProcess(
            [], 1, json.dumps(diagnose(resources)), ""
        )
    )
    result = lab.run_isolated(environment=environment(), run_fn=run)
    assert result["stages"] == [("P", "FALHA")]
    assert not lab.approved(result)


def test_untrusted_category_is_not_reprinted(resources):
    result = diagnose(resources)
    result["outcome"] = SENSITIVE
    run = MagicMock(
        return_value=subprocess.CompletedProcess([], 0, json.dumps(result), SENSITIVE)
    )
    received = lab.run_isolated(environment=environment(), run_fn=run)
    assert received["outcome"] == "falha_supervisor"
    assert SENSITIVE not in repr(received)


def test_worker_sanitizes_invalid_configuration(monkeypatch, capsys):
    monkeypatch.setattr(
        lab.DatabaseConfig,
        "from_env",
        MagicMock(side_effect=ValueError(SENSITIVE)),
    )
    assert lab._worker() == 1
    payload = capsys.readouterr().out
    assert SENSITIVE not in payload
    assert json.loads(payload)["stages"] == [["A", "FALHA"]]


def test_main_success_output_and_exit(resources, monkeypatch, capsys):
    result = diagnose(resources)
    result["stages"].append(("P", "OK"))
    monkeypatch.setattr(lab.sys, "argv", ["lab_timeout.py"])
    monkeypatch.setattr(lab, "run_isolated", lambda: result)
    with pytest.raises(SystemExit) as error:
        lab.main()
    assert error.value.code == 0
    output = capsys.readouterr().out
    assert "tempo_decorrido_s=15.200" in output
    assert "timeout_odbc_confirmado=SIM" in output
    assert "encerramento=OK" in output
    assert SENSITIVE not in output


def test_main_output_and_exit_for_external_limit(monkeypatch, capsys):
    monkeypatch.setattr(lab.sys, "argv", ["lab_timeout.py"])
    result = lab._result()
    result["stages"] = [("X", "FALHA")]
    result["outcome"] = "limite_externo"
    monkeypatch.setattr(lab, "run_isolated", lambda: result)
    with pytest.raises(SystemExit) as error:
        lab.main()
    assert error.value.code == 1
    assert capsys.readouterr().out.splitlines() == [
        "X FALHA",
        "timeout_configurado_s=15",
        "tempo_decorrido_s=indisponivel",
        "timeout_odbc_confirmado=NAO",
        "resultado_consulta=limite_externo",
        "encerramento=NAO_CONFIRMADO",
    ]
