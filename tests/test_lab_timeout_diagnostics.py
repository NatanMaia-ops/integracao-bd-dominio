"""Diagnósticos estruturados e exceções realistas, sem executar SQL."""

import ctypes
import importlib.util
import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pyodbc
import pytest

spec = importlib.util.spec_from_file_location(
    "lab_timeout_diagnostics", Path(__file__).with_name("lab_timeout.py")
)
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)
native = importlib.import_module("lab_request_timeout")
SENSITIVE = "synthetic-private-message-not-for-output"


def diagnostic_api(records):
    api = MagicMock()
    api.SQLExecDirectW.return_value = -1

    def read(kind, handle, number, state, code, message, size, length):
        assert kind == 3 and message is None and size == 0
        if number > len(records):
            return 100
        state.value = records[number - 1][0]
        ctypes.cast(code, ctypes.POINTER(ctypes.c_int32)).contents.value = records[
            number - 1
        ][1]
        return 1

    api.SQLGetDiagRecW.side_effect = read
    return api


def observe(records, *, elapsed=15.047, api=None):
    report = native.empty_diagnostics()
    api = api or diagnostic_api(records)
    outcome, observed_elapsed = native.observe_native_wait(
        MagicMock(hstmt=ctypes.c_void_p(123)),
        api,
        lab.WAIT_SQL,
        MagicMock(side_effect=[100, 100 + elapsed]),
        diagnostics=report,
    )
    native.validate_diagnostics(report)
    return outcome, observed_elapsed, report


def result_for(records):
    outcome, elapsed, report = observe(records)
    result = lab._result("native")
    result.update(
        stages=[(code, "OK") for code in lab.NATIVE_STAGES],
        elapsed=elapsed,
        outcome=outcome,
        diagnostics=report,
    )
    if outcome != "timeout_nativo":
        result["stages"][lab.NATIVE_STAGES.index("T")] = ("T", "FALHA")
    return result


def environment():
    return {
        "IBD_LAB_AUTHORIZED": "yes",
        "IBD_LAB_TIMEOUT_EXPIRATION_RUN": "yes",
        "IBD_LAB_TIMEOUT_MODE": "native",
        "IBD_LAB_REQUEST_TIMEOUT_SET_AUTHORIZED": "yes",
    }


def test_b18_lab_driver_pair_needs_complete_supervised_result(monkeypatch, capsys):
    result = result_for([("HY000", -1043)])
    result["stages"].append(("P", "OK"))
    assert lab.approved(result)
    assert result["diagnostics"]["category"] == "par_odbc_compativel"
    monkeypatch.setattr(lab.sys, "argv", ["lab_timeout.py"])
    monkeypatch.setattr(lab, "run_isolated", lambda: result)
    with pytest.raises(SystemExit) as error:
        lab.main()
    assert error.value.code == 0
    output = capsys.readouterr().out
    assert "tempo_decorrido_s=15.047" in output
    assert "diagnostico_origem=SQLGetDiagRecW" in output
    assert "diagnostico_1_sqlstate=HY000" in output
    assert "diagnostico_1_codigo_nativo=-1043" in output
    assert "timeout_nativo_confirmado=SIM" in output
    assert "encerramento=OK" in output
    assert SENSITIVE not in output


def test_b18_compatible_pair_cannot_override_supervisor_failure(monkeypatch, capsys):
    result = result_for([("HY000", -1043)])
    result["stages"].append(("P", "FALHA"))
    monkeypatch.setattr(lab.sys, "argv", ["lab_timeout.py"])
    monkeypatch.setattr(lab, "run_isolated", lambda: result)
    with pytest.raises(SystemExit) as error:
        lab.main()
    assert error.value.code == 1
    output = capsys.readouterr().out
    assert "P FALHA" in output
    assert "encerramento=OK" in output  # limpeza e supervisor são controles distintos


@pytest.mark.parametrize(
    "records,category,accepted",
    [
        ([("57W01", -1043)], "par_nativo_confirmado", True),
        ([("HY000", -1043)], "par_odbc_compativel", True),
        ([("HY000", -1043)] * 2, "par_odbc_compativel", True),
        ([("57W01", 0)], "codigo_nativo_divergente", False),
        ([("HY000", 0)], "erro_nao_relacionado", False),
        ([("HY000", -1)], "erro_nao_relacionado", False),
        ([("42000", -131)], "erro_nao_relacionado", False),
        ([("57W01", -1043), ("01000", 0)], "diagnosticos_mistos", False),
        ([("HY000", -1043), ("57W01", -1043)], "pares_compativeis_confirmados", True),
        ([("HY000", -1043), ("HYT00", -1043)], "diagnosticos_mistos", False),
        ([("HY000", -1043), ("HY008", -1043)], "diagnosticos_mistos", False),
        ([("HY000", -1043), ("42000", -1043)], "diagnosticos_mistos", False),
        ([("HY000", -1043), ("HY000", 0)], "diagnosticos_mistos", False),
        ([], "sem_registros", False),
        ([("57W01", -1043)] * 9, "limite_excedido", False),
    ],
)
def test_each_diagnostic_record_retains_its_own_structured_state_and_code(
    records, category, accepted
):
    result = result_for(records)
    assert result["diagnostics"]["source"] == "SQLGetDiagRecW"
    assert result["diagnostics"]["category"] == category
    assert result["diagnostics"]["records"] == [
        {"sqlstate": state, "native_code": code} for state, code in records[:8]
    ]
    assert lab.approved(result) == accepted


@pytest.mark.parametrize("state", ["57W01", "HY000"])
def test_partial_pair_before_diagnostic_api_failure_never_approves(state):
    api = diagnostic_api([(state, -1043)])
    original = api.SQLGetDiagRecW.side_effect
    api.SQLGetDiagRecW.side_effect = lambda *args: (
        -1 if args[2] == 2 else original(*args)
    )
    outcome, _, report = observe([], api=api)
    assert outcome == "diagnostico_nao_confirmado"
    assert report["records"] == [{"sqlstate": state, "native_code": -1043}]
    assert report["category"] == "falha_api"
    assert native.classify_native_diagnostics(report) != "timeout_nativo"


@pytest.mark.parametrize("state", ["", "bad", "57w01", "A\nB00", "C:/xx"])
def test_malformed_api_state_is_suppressed_without_affecting_cleanup_policy(state):
    outcome, _, report = observe([(state, -1043)])
    assert outcome == "diagnostico_nao_confirmado"
    assert report["category"] == "campos_invalidos"
    assert report["records"] == [{"sqlstate": None, "native_code": -1043}]


@pytest.mark.parametrize(
    "error,state",
    [
        (
            pyodbc.Error(
                "57W01",
                "[57W01] [SAP][ODBC Driver][SQL Anywhere] Request interrupted due to timeout (-1043) (SQLExecDirectW) "
                + SENSITIVE,
            ),
            "57W01",
        ),
        (
            pyodbc.Error(
                "HY000",
                "[HY000] [SAP][ODBC Driver][SQL Anywhere] SQLSTATE 57W01 (-1043) "
                + SENSITIVE,
            ),
            "HY000",
        ),
        (
            pyodbc.Error(
                "57W01", "[57W01] Request interrupted due to timeout " + SENSITIVE
            ),
            "57W01",
        ),
        (
            pyodbc.Error(
                "HY000",
                "[HY000] failure (-1043); [57W01] another diagnostic (-1043) "
                + SENSITIVE,
            ),
            "HY000",
        ),
        (pyodbc.Error("42000", "[42000] syntax error (-131) " + SENSITIVE), "42000"),
        (pyodbc.Error("HY000", "malformed ((-1043 [57W01 " + SENSITIVE), "HY000"),
        (pyodbc.Error("[57W01] body (-1043) " + SENSITIVE, "57W01"), None),
        (pyodbc.Error("57W01", SENSITIVE, -1043), "57W01"),
        (pyodbc.Error(), None),
    ],
)
def test_pyodbc_exception_formats_cannot_supply_a_structured_native_code(error, state):
    report = native.summarize_pyodbc_error(error, pyodbc.Error)
    native.validate_diagnostics(report)
    assert report["source"] == "pyodbc.Error.args"
    assert report["records"] == (
        [] if state is None else [{"sqlstate": state, "native_code": None}]
    )
    assert native.classify_native_diagnostics(report) == "diagnostico_nao_confirmado"
    assert SENSITIVE not in repr(report)


@pytest.mark.parametrize(
    "field,value",
    [
        ("source", SENSITIVE),
        ("category", SENSITIVE),
        ("records", [{"sqlstate": SENSITIVE, "native_code": -1043}]),
        ("records", [{"sqlstate": "57W01", "native_code": SENSITIVE}]),
        ("records", [{"sqlstate": "57W01", "native_code": True}]),
        ("records", [{"sqlstate": "57W01", "native_code": 2**40}]),
        (
            "records",
            [{"sqlstate": "57W01", "native_code": -1043, "message": SENSITIVE}],
        ),
        ("records", [{"sqlstate": "57W01"}]),
        ("records", [{"sqlstate": "57W01", "native_code": -1043}] * 9),
    ],
)
def test_supervisor_rejects_unsafe_or_malformed_diagnostic_fields(field, value):
    result = result_for([("57W01", -1043)])
    result["diagnostics"][field] = value
    run = MagicMock(
        return_value=subprocess.CompletedProcess([], 0, json.dumps(result), SENSITIVE)
    )
    received = lab.run_isolated(environment=environment(), run_fn=run)
    assert received["stages"] == [("P", "FALHA")]
    assert SENSITIVE not in repr(received)


def test_origin_from_exception_never_substitutes_native_api_evidence():
    result = result_for([("HY000", -1043)])
    result["diagnostics"]["source"] = "pyodbc.Error.args"
    assert not lab.approved(result)


@pytest.mark.parametrize(
    "change",
    [
        lambda result: result.update(elapsed=13.9),
        lambda result: result.update(elapsed=25.1),
        lambda result: result["stages"].__setitem__(0, ("A", "FALHA")),
        lambda result: result["stages"].__setitem__(
            lab.NATIVE_STAGES.index("D"), ("D", "FALHA")
        ),
        lambda result: result["stages"].__setitem__(
            lab.NATIVE_STAGES.index("V"), ("V", "FALHA")
        ),
        lambda result: result["stages"].__setitem__(
            lab.NATIVE_STAGES.index("R"), ("R", "FALHA")
        ),
        lambda result: result["stages"].__setitem__(
            lab.NATIVE_STAGES.index("G"), ("G", "FALHA")
        ),
        lambda result: result["stages"].__setitem__(
            lab.NATIVE_STAGES.index("H"), ("H", "FALHA")
        ),
        lambda result: result.update(outcome="concluida_sem_timeout"),
        lambda result: result.update(outcome="limite_externo"),
        lambda result: result.update(odbc_timeout=True),
    ],
)
def test_compatible_odbc_pair_never_overrides_other_required_controls(change):
    result = result_for([("HY000", -1043)])
    assert lab.approved(result)
    change(result)
    assert not lab.approved(result)
