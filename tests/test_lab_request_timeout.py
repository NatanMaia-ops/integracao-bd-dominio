"""Ensaio nativo exclusivamente com ODBC, relógio e processos simulados."""

import ctypes
import importlib.util
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pyodbc
import pytest

spec = importlib.util.spec_from_file_location(
    "lab_timeout_native", Path(__file__).with_name("lab_timeout.py")
)
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)
native = importlib.import_module("lab_request_timeout")
SENSITIVE = "synthetic-sensitive-message"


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
    return lab.DatabaseConfig(**values)


@pytest.fixture
def resources(monkeypatch):
    cursors = [MagicMock(hstmt=ctypes.c_void_p(number)) for number in range(101, 106)]
    cursors[0].fetchone.return_value = (
        "IBD_M32_LAB",
        "contabil_atual",
        str(lab.EXPECTED_FILE),
    )
    cursors[2].fetchone.return_value = ("15",)
    cursors[4].fetchone.return_value = (15,)
    connection = MagicMock()
    connection.cursor.side_effect = cursors
    api = MagicMock()
    attributes = {}
    events = []
    records = [("57W01", -1043)]

    for index, cursor in enumerate(cursors):
        cursor.close.side_effect = lambda index=index: events.append(("close", index))
        cursor.execute.side_effect = lambda sql, index=index: events.append(
            ("execute", index, sql)
        )

    def set_attr(handle, attribute, value, length):
        assert attribute == 0
        attributes[handle.value] = value.value or 0
        return 0

    def get_attr(handle, attribute, value, size, length):
        assert attribute == 0
        ctypes.cast(value, ctypes.POINTER(ctypes.c_size_t)).contents.value = attributes[
            handle.value
        ]
        return 0

    def execute_wait(handle, sql, length):
        assert handle.value == 104 and sql == lab.WAIT_SQL and length == -3
        assert attributes[handle.value] == 0
        events.append(("wait",))
        return -1

    def diagnostic(kind, handle, number, state, code, message, size, length):
        assert kind == 3 and handle.value == 104
        assert message is None and size == 0
        events.append(("diagnostic", number))
        if number > len(records):
            return 100
        state.value = records[number - 1][0]
        ctypes.cast(code, ctypes.POINTER(ctypes.c_int32)).contents.value = records[
            number - 1
        ][1]
        # Mensagem não solicitada: SUCCESS_WITH_INFO por truncamento é esperado.
        return 1

    api.SQLSetStmtAttr.side_effect = set_attr
    api.SQLGetStmtAttr.side_effect = get_attr
    api.SQLExecDirectW.side_effect = execute_wait
    api.SQLGetDiagRecW.side_effect = diagnostic
    monkeypatch.setattr(lab, "load_native_api", lambda: api)
    return SimpleNamespace(
        connection=connection,
        cursors=cursors,
        api=api,
        attributes=attributes,
        events=events,
        records=records,
        connect=MagicMock(return_value=connection),
    )


def diagnose(resources, *, elapsed=15.2, **changes):
    arguments = {
        "authorized": True,
        "expiration_authorized": True,
        "native_set_authorized": True,
        "mode": "native",
        "connect_fn": resources.connect,
        "clock": MagicMock(side_effect=[100, 100 + elapsed]),
    }
    arguments.update(changes)
    return lab.diagnose_timeout(config(), **arguments)


def test_native_timeout_checks_connection_option_and_all_resources(resources, capsys):
    result = diagnose(resources)
    assert lab.approved(result) and result["mode"] == "native"
    assert result["outcome"] == "timeout_nativo" and not result["odbc_timeout"]
    assert result["stages"] == [(stage, "OK") for stage in lab.NATIVE_STAGES]
    resources.connect.assert_called_once()
    args, kwargs = resources.connect.call_args
    assert args[0].endswith(";LINKS=SharedMemory;ASTART=NO")
    assert "Host=" not in args[0]
    assert kwargs == {"autocommit": False, "timeout": 5}
    assert resources.events.index(("close", 0)) < resources.events.index(
        ("execute", 1, native.SET_REQUEST_TIMEOUT_SQL)
    )
    assert resources.events.index(("execute", 2, native.REQUEST_TIMEOUT_SQL)) < (
        resources.events.index(("wait",))
    )
    wait_index = resources.events.index(("wait",))
    assert resources.events[wait_index + 1] == ("diagnostic", 1)
    resources.api.SQLExecDirectW.assert_called_once()
    resources.cursors[3].execute.assert_not_called()
    assert resources.attributes == {101: 15, 102: 15, 103: 15, 104: 0, 105: 15}
    for cursor in resources.cursors:
        cursor.close.assert_called_once()
    resources.connection.rollback.assert_called_once()
    resources.connection.close.assert_called_once()
    assert SENSITIVE not in repr(result) + capsys.readouterr().out
    resources.cursors[1].execute.assert_called_once_with(
        "SET TEMPORARY OPTION request_timeout = 15"
    )


@pytest.mark.parametrize(
    "flag", ["authorized", "expiration_authorized", "native_set_authorized"]
)
def test_independent_set_authorization_required_before_connect(resources, flag):
    result = diagnose(resources, **{flag: False})
    assert result["stages"] == [("A", "FALHA")]
    resources.connect.assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [
        {"server": "another-instance"},
        {"database": "another-database"},
        {"driver": "another-driver"},
        {"host": "localhost"},
        {"host": "false"},
        {"password": "synthetic;LINKS=TCPIP"},
    ],
)
def test_destination_config_rejected_before_connect(resources, changes):
    result = lab.diagnose_timeout(
        config(**changes),
        authorized=True,
        expiration_authorized=True,
        native_set_authorized=True,
        mode="native",
        connect_fn=resources.connect,
    )
    assert result["stages"] == [("A", "FALHA")]
    resources.connect.assert_not_called()


@pytest.mark.parametrize(
    "identity,stage",
    [
        (("wrong", "contabil_atual", str(lab.EXPECTED_FILE)), "C"),
        (("IBD_M32_LAB", "wrong", str(lab.EXPECTED_FILE)), "C"),
        (("IBD_M32_LAB", "contabil_atual", r"C:\wrong\contabil.db"), "D"),
    ],
)
def test_effective_identity_rejected_before_any_set(resources, identity, stage):
    resources.cursors[0].fetchone.return_value = identity
    result = diagnose(resources)
    assert (stage, "FALHA") in result["stages"]
    resources.cursors[1].execute.assert_not_called()
    resources.api.SQLExecDirectW.assert_not_called()
    resources.connection.rollback.assert_called_once()
    resources.connection.close.assert_called_once()


@pytest.mark.parametrize(
    "row", [None, (None,), (0,), (14,), (16,), (True,), ("15x",), (15, 1)]
)
def test_effective_option_must_be_exactly_15_before_wait(resources, row):
    resources.cursors[2].fetchone.return_value = row
    result = diagnose(resources)
    assert ("V", "FALHA") in result["stages"] and not lab.approved(result)
    resources.cursors[2].close.assert_called_once()
    resources.api.SQLExecDirectW.assert_not_called()
    resources.connection.rollback.assert_called_once()
    resources.connection.close.assert_called_once()


def test_set_failure_does_not_continue_or_disclose_exception(resources):
    resources.cursors[1].execute.side_effect = RuntimeError(SENSITIVE)
    result = diagnose(resources)
    assert ("S", "FALHA") in result["stages"]
    resources.cursors[2].execute.assert_not_called()
    resources.api.SQLExecDirectW.assert_not_called()
    assert SENSITIVE not in repr(result)


def test_identity_cursor_must_close_before_setting_option(resources):
    resources.cursors[0].close.side_effect = RuntimeError(SENSITIVE)
    result = diagnose(resources)
    assert ("I", "FALHA") in result["stages"]
    resources.cursors[1].execute.assert_not_called()
    resources.connection.rollback.assert_called_once()
    resources.connection.close.assert_called_once()


def test_unverifiable_zero_odbc_timeout_blocks_native_wait(resources):
    get_attr = resources.api.SQLGetStmtAttr.side_effect

    def get(handle, *args):
        if handle.value == 104:
            return -1
        return get_attr(handle, *args)

    resources.api.SQLGetStmtAttr.side_effect = get
    result = diagnose(resources)
    assert ("W", "FALHA") in result["stages"] and not lab.approved(result)
    resources.api.SQLExecDirectW.assert_not_called()


@pytest.mark.parametrize(
    "records,expected",
    [
        ([("57W01", -1043)], "timeout_nativo"),
        ([("57W01", -1)], "diagnostico_nao_confirmado"),
        ([("HY000", -1043)], "timeout_nativo"),
        ([("HY000", -1043), ("57W01", -1043)], "timeout_nativo"),
        ([("HY000", 0)], "diagnostico_nao_confirmado"),
        ([("HYT00", -1043)], "timeout_odbc_nao_aceito"),
        ([("HY008", -1043)], "cancelamento_nao_confirmado"),
        ([("42000", -1043)], "diagnostico_nao_confirmado"),
        ([], "diagnostico_nao_confirmado"),
        ([("57W01", -1043), ("HY000", 0)], "diagnostico_nao_confirmado"),
        ([("57W01", -1043), ("HYT00", 0)], "timeout_odbc_nao_aceito"),
        ([("57W01", -1043)] * 9, "diagnostico_nao_confirmado"),
    ],
)
def test_native_timeout_requires_exact_structured_pair(resources, records, expected):
    resources.records[:] = records
    result = diagnose(resources)
    assert result["outcome"] == expected
    assert lab.approved(result) == (expected == "timeout_nativo")
    assert not result["odbc_timeout"]


@pytest.mark.parametrize(
    "elapsed,accepted",
    [(0, False), (13.9, False), (14, True), (25, True), (25.1, False), (30, False)],
)
def test_native_timeout_temporal_window(resources, elapsed, accepted):
    assert lab.approved(diagnose(resources, elapsed=elapsed)) == accepted


@pytest.mark.parametrize("status", [0, 1, 100, -2, 2])
def test_normal_completion_or_unexpected_status_cannot_approve(resources, status):
    resources.api.SQLExecDirectW.side_effect = None
    resources.api.SQLExecDirectW.return_value = status
    result = diagnose(resources, elapsed=30)
    assert not lab.approved(result) and ("T", "FALHA") in result["stages"]
    resources.api.SQLGetDiagRecW.assert_not_called()


def test_diagnostic_failure_is_fail_closed_and_cleanup_is_attempted(resources):
    resources.api.SQLGetDiagRecW.side_effect = RuntimeError(SENSITIVE)
    result = diagnose(resources)
    assert ("T", "FALHA") in result["stages"] and not lab.approved(result)
    resources.connection.rollback.assert_called_once()
    resources.connection.close.assert_called_once()
    assert SENSITIVE not in repr(result)
    assert result["diagnostics"]["category"] == "falha_api"


@pytest.mark.parametrize("status", [-1, -2, 2])
def test_diagnostic_api_rejected_or_unsupported_never_confirms(resources, status):
    resources.api.SQLGetDiagRecW.side_effect = None
    resources.api.SQLGetDiagRecW.return_value = status
    result = diagnose(resources)
    assert result["outcome"] == "diagnostico_nao_confirmado"
    assert not lab.approved(result)
    assert result["diagnostics"] == {
        "source": "SQLGetDiagRecW",
        "category": "falha_api",
        "records": [],
    }


def test_native_execution_error_is_sanitized(resources):
    resources.api.SQLExecDirectW.side_effect = OSError(SENSITIVE)
    result = diagnose(resources)
    assert ("T", "FALHA") in result["stages"] and not lab.approved(result)
    resources.connection.rollback.assert_called_once()
    resources.connection.close.assert_called_once()
    assert SENSITIVE not in repr(result)
    assert result["diagnostics"]["source"] == "SQLExecDirectW"
    assert result["diagnostics"]["category"] == "falha_execucao"


def test_option_changed_after_timeout_rejects_approval(resources):
    resources.cursors[4].fetchone.return_value = (0,)
    result = diagnose(resources)
    assert ("R", "FALHA") in result["stages"] and not lab.approved(result)


def test_property_cursor_close_failure_is_not_approval(resources):
    resources.cursors[4].close.side_effect = RuntimeError(SENSITIVE)
    result = diagnose(resources)
    assert ("R", "FALHA") in result["stages"] and not lab.approved(result)
    resources.cursors[3].close.assert_called_once()
    resources.connection.rollback.assert_called_once()
    resources.connection.close.assert_called_once()


@pytest.mark.parametrize("method,stage", [("rollback", "G"), ("close", "H")])
def test_native_cleanup_failure_is_not_approval(resources, method, stage):
    getattr(resources.connection, method).side_effect = RuntimeError(SENSITIVE)
    result = diagnose(resources)
    assert (stage, "FALHA") in result["stages"] and not lab.approved(result)
    resources.connection.rollback.assert_called_once()
    resources.connection.close.assert_called_once()


def test_wait_cursor_close_failure_is_not_approval(resources):
    resources.cursors[3].close.side_effect = RuntimeError(SENSITIVE)
    result = diagnose(resources)
    assert ("J", "FALHA") in result["stages"] and not lab.approved(result)
    resources.connection.rollback.assert_called_once()
    resources.connection.close.assert_called_once()


def test_pooling_disabled_before_first_real_backend_call_with_mock_connection(
    resources, monkeypatch, mock_odbc
):
    def connect(*args, **kwargs):
        assert mock_odbc.pooling is False
        return resources.connection

    monkeypatch.setattr(lab, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(lab, "_SUPERVISED_WORKER", True)
    monkeypatch.setattr(mock_odbc, "connect", connect)
    assert lab.approved(diagnose(resources, connect_fn=None))


def environment():
    return {
        "IBD_LAB_AUTHORIZED": "yes",
        "IBD_LAB_TIMEOUT_EXPIRATION_RUN": "yes",
        "IBD_LAB_TIMEOUT_MODE": "native",
        "IBD_LAB_REQUEST_TIMEOUT_SET_AUTHORIZED": "yes",
        "IBD_DB_PASSWORD": SENSITIVE,
    }


def test_supervisor_and_native_mode_protocol(resources):
    payload = diagnose(resources)
    run = MagicMock(
        return_value=subprocess.CompletedProcess([], 0, json.dumps(payload), "")
    )
    result = lab.run_isolated(environment=environment(), run_fn=run)
    assert lab.approved(result) and ("P", "OK") in result["stages"]
    assert run.call_args.kwargs["timeout"] == 45
    assert SENSITIVE not in repr(run.call_args.args)


def test_no_child_without_independent_set_authorization():
    env = environment()
    del env["IBD_LAB_REQUEST_TIMEOUT_SET_AUTHORIZED"]
    run = MagicMock()
    result = lab.run_isolated(environment=env, run_fn=run)
    assert result["stages"] == [("A", "FALHA")]
    run.assert_not_called()


def test_native_cli_only_reports_confirmation_after_supervised_success(
    resources, monkeypatch, capsys
):
    result = diagnose(resources)
    result["stages"].append(("P", "OK"))
    monkeypatch.setattr(lab.sys, "argv", ["lab_timeout.py"])
    monkeypatch.setattr(lab, "run_isolated", lambda: result)
    with pytest.raises(SystemExit) as error:
        lab.main()
    assert error.value.code == 0
    output = capsys.readouterr().out
    assert "timeout_nativo_confirmado=SIM" in output
    assert "timeout_odbc_confirmado=NAO" in output
    assert "encerramento=OK" in output
    assert SENSITIVE not in output


def test_native_cli_rejects_missing_supervisor_confirmation(resources, monkeypatch):
    result = diagnose(resources)
    monkeypatch.setattr(lab.sys, "argv", ["lab_timeout.py"])
    monkeypatch.setattr(lab, "run_isolated", lambda: result)
    with pytest.raises(SystemExit) as error:
        lab.main()
    assert error.value.code == 1


def test_native_worker_invalid_configuration_preserves_mode_without_leaks(
    monkeypatch, capsys
):
    monkeypatch.setenv("IBD_LAB_TIMEOUT_MODE", "native")
    monkeypatch.setattr(
        lab.DatabaseConfig, "from_env", MagicMock(side_effect=ValueError(SENSITIVE))
    )
    assert lab._worker() == 1
    payload = capsys.readouterr().out
    assert SENSITIVE not in payload
    assert json.loads(payload)["mode"] == "native"
    assert json.loads(payload)["stages"] == [["A", "FALHA"]]


def test_native_external_limit_discards_partial_success(resources):
    run = MagicMock(
        side_effect=subprocess.TimeoutExpired(
            "worker", 45, output=json.dumps(diagnose(resources)), stderr=SENSITIVE
        )
    )
    result = lab.run_isolated(environment=environment(), run_fn=run)
    assert result["stages"] == [("X", "FALHA")]
    assert result["mode"] == "native" and result["outcome"] == "limite_externo"
    assert not lab.approved(result) and SENSITIVE not in repr(result)


def test_wrong_worker_mode_is_not_accepted(resources):
    payload = diagnose(resources)
    payload["mode"] = "odbc"
    run = MagicMock(
        return_value=subprocess.CompletedProcess([], 0, json.dumps(payload), "")
    )
    result = lab.run_isolated(environment=environment(), run_fn=run)
    assert result["stages"] == [("P", "FALHA")]


def test_native_success_does_not_authorize_catalog(resources, monkeypatch):
    monkeypatch.delenv("IBD_LAB_QUERY_TIMEOUT_VERIFIED", raising=False)
    assert lab.approved(diagnose(resources))
    assert "IBD_LAB_QUERY_TIMEOUT_VERIFIED" not in lab.os.environ
    catalog = importlib.import_module("lab_catalog")
    connect = MagicMock()
    result = catalog.diagnose_catalog(
        config(), authorized=True, mode="catalog", connect_fn=connect
    )
    assert result["stages"] == [("A", "FALHA")]
    connect.assert_not_called()


def test_native_api_signatures_do_not_request_error_messages(monkeypatch):
    api = MagicMock()
    monkeypatch.setattr(native, "_load_timeout_api", lambda: api)
    assert native.load_native_api() is api
    assert api.SQLExecDirectW.argtypes == [
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.c_int32,
    ]
    assert api.SQLExecDirectW.restype is ctypes.c_int16
    assert api.SQLGetDiagRecW.argtypes[4] == ctypes.POINTER(ctypes.c_int32)
    assert api.SQLGetDiagRecW.restype is ctypes.c_int16
