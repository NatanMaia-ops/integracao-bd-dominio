"""Etapas B2a–B2d e probe supervisionado sem conexão ou driver reais."""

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
    "lab_timeout_connection", Path(__file__).with_name("lab_timeout.py")
)
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)
SENSITIVE = "synthetic-private-value"


def config():
    return lab.DatabaseConfig(
        server="IBD_M32_LAB",
        database="contabil_atual",
        driver="SQL Anywhere 17",
        user="synthetic-user",
        password=SENSITIVE,
    )


def environment():
    return {
        "IBD_DB_SERVER": "IBD_M32_LAB",
        "IBD_DB_NAME": "contabil_atual",
        "IBD_DB_DRIVER": "SQL Anywhere 17",
        "IBD_DB_USER": "synthetic-user",
        "IBD_DB_PASSWORD": SENSITIVE,
        "IBD_LAB_AUTHORIZED": "yes",
        "IBD_LAB_TIMEOUT_EXPIRATION_RUN": "yes",
        "IBD_LAB_TIMEOUT_MODE": "native",
        "IBD_LAB_TIMEOUT_CONNECT_ONLY": "yes",
        "SystemRoot": "synthetic-system",
        "PATH": "synthetic-runtime-path",
    }


@pytest.fixture
def resources(monkeypatch):
    cursor = MagicMock(hstmt=ctypes.c_void_p(123))
    cursor.fetchone.return_value = (
        "IBD_M32_LAB",
        "contabil_atual",
        str(lab.EXPECTED_FILE),
    )
    connection = MagicMock()
    connection.cursor.return_value = cursor
    backend = SimpleNamespace(
        Error=pyodbc.Error,
        drivers=MagicMock(return_value=["SQL Anywhere 17"]),
        connect=MagicMock(return_value=connection),
        pooling=True,
    )
    api = MagicMock()
    api.SQLSetStmtAttr.return_value = 0

    def read_attr(handle, attribute, value, size, length):
        ctypes.cast(value, ctypes.POINTER(ctypes.c_size_t)).contents.value = 15
        return 0

    api.SQLGetStmtAttr.side_effect = read_attr
    monkeypatch.setattr(lab, "_load_pyodbc", MagicMock(return_value=backend))
    monkeypatch.setattr(lab, "_load_timeout_api", MagicMock(return_value=api))
    monkeypatch.setattr(
        lab,
        "load_native_api",
        MagicMock(side_effect=AssertionError("Modo completo proibido")),
    )
    return SimpleNamespace(
        cursor=cursor, connection=connection, backend=backend, api=api
    )


def diagnose(resources, **changes):
    options = {
        "authorized": True,
        "expiration_authorized": True,
        "mode": "native",
        "connection_only": True,
        "native_set_authorized": False,
        "connect_fn": resources.backend.connect,
        "received_environment": environment(),
    }
    options.update(changes)
    return lab.diagnose_timeout(config(), **options)


def test_b2a_import_failure_is_categorized_and_never_connects(resources, monkeypatch):
    monkeypatch.setattr(
        lab, "_load_pyodbc", MagicMock(side_effect=ImportError(SENSITIVE))
    )
    result = diagnose(resources)
    assert result["stages"] == [("A", "OK"), ("B1", "OK"), ("B2a", "FALHA")]
    resources.backend.drivers.assert_not_called()
    resources.backend.connect.assert_not_called()
    assert SENSITIVE not in repr(result)


@pytest.mark.parametrize("fault", ["missing", "exception", "32bit"])
def test_b2b_driver_or_architecture_failure_stops_before_connect(
    resources, monkeypatch, fault
):
    if fault == "missing":
        resources.backend.drivers.return_value = ["another-driver"]
    elif fault == "exception":
        resources.backend.drivers.side_effect = RuntimeError(SENSITIVE)
    else:
        monkeypatch.setattr(lab.struct, "calcsize", lambda _: 4)
    result = diagnose(resources)
    assert ("B2a", "OK") in result["stages"]
    assert result["stages"][-1] == ("B2b", "FALHA")
    resources.backend.connect.assert_not_called()
    assert SENSITIVE not in repr(result)


def test_pooling_disabled_before_driver_enumeration(resources):
    def drivers():
        assert resources.backend.pooling is False
        return ["SQL Anywhere 17"]

    resources.backend.drivers.side_effect = drivers
    assert lab.approved(diagnose(resources))


@pytest.mark.parametrize(
    "field",
    [
        "IBD_DB_SERVER",
        "IBD_DB_NAME",
        "IBD_DB_DRIVER",
        "IBD_DB_USER",
        "IBD_DB_PASSWORD",
        "IBD_DB_HOST",
    ],
)
def test_b2c_configuration_received_must_match_in_memory_without_exposure(
    resources, field
):
    env = environment()
    env[field] = "synthetic-divergent-value"
    result = diagnose(resources, received_environment=env)
    assert ("B2b", "OK") in result["stages"]
    assert result["stages"][-1] == ("B2c", "FALHA")
    resources.backend.connect.assert_not_called()
    assert SENSITIVE not in repr(result) and "divergent" not in repr(result)


@pytest.mark.parametrize(
    "state,expected",
    [
        ("IM002", "driver_ou_dsn_indisponivel"),
        ("IM003", "driver_nao_carregado"),
        ("IM014", "arquitetura_incompativel"),
        ("28000", "autenticacao_rejeitada"),
        ("HYT00", "timeout_na_abertura"),
        ("HYT01", "timeout_na_abertura"),
        ("08001", "conexao_indisponivel"),
        ("08S01", "comunicacao_interrompida"),
        ("HY000", "erro_nao_classificado"),
        ("ZZZZZ", "erro_nao_classificado"),
    ],
)
def test_b2d_reports_only_whitelisted_failure_category(resources, state, expected):
    resources.backend.connect.side_effect = pyodbc.Error(state, "28000 " + SENSITIVE)
    result = diagnose(resources)
    assert ("B2c", "OK") in result["stages"]
    assert result["stages"][-1] == ("B2d", "FALHA")
    assert result["connection_failure"] == expected
    assert SENSITIVE not in repr(result)
    resources.connection.cursor.assert_not_called()


def test_non_odbc_exception_cannot_claim_authentication_failure(resources):
    resources.backend.connect.side_effect = RuntimeError("28000", SENSITIVE)
    result = diagnose(resources)
    assert result["connection_failure"] == "erro_nao_classificado"


def test_successful_connection_probe_only_queries_identity_and_closes(resources):
    result = diagnose(resources)
    assert result["connection_only"] and lab.approved(result)
    assert result["outcome"] == "conexao_confirmada"
    assert result["elapsed"] is None and not result["odbc_timeout"]
    assert result["stages"] == [(code, "OK") for code in lab.CONNECTION_STAGES]
    args, kwargs = resources.backend.connect.call_args
    assert args[0].endswith(";LINKS=SharedMemory;ASTART=NO")
    assert kwargs == {"autocommit": False, "timeout": 5}
    resources.cursor.execute.assert_called_once()
    assert " ".join(resources.cursor.execute.call_args.args[0].split()) == (
        "SELECT PROPERTY('Name'), DB_PROPERTY('Name'), DB_PROPERTY('File')"
    )
    resources.cursor.close.assert_called_once()
    resources.connection.rollback.assert_called_once()
    resources.connection.close.assert_called_once()
    lab.load_native_api.assert_not_called()
    resources.api.SQLExecDirectW.assert_not_called()


def test_connection_probe_cannot_set_even_if_set_authorization_present(resources):
    assert lab.approved(diagnose(resources, native_set_authorized=True))
    assert resources.cursor.execute.call_count == 1
    lab.load_native_api.assert_not_called()


def test_effective_physical_identity_remains_mandatory(resources):
    resources.cursor.fetchone.return_value = (
        "IBD_M32_LAB",
        "contabil_atual",
        r"C:\wrong.db",
    )
    result = diagnose(resources)
    assert ("D", "FALHA") in result["stages"] and not lab.approved(result)
    resources.connection.rollback.assert_called_once()
    resources.connection.close.assert_called_once()


@pytest.mark.parametrize("method,stage", [("rollback", "G"), ("close", "H")])
def test_connection_probe_cleanup_failure_rejects_approval(resources, method, stage):
    getattr(resources.connection, method).side_effect = RuntimeError(SENSITIVE)
    result = diagnose(resources)
    assert (stage, "FALHA") in result["stages"] and not lab.approved(result)
    resources.connection.close.assert_called_once()
    assert SENSITIVE not in repr(result)


def test_supervisor_forwards_complete_environment_and_uses_same_interpreter(resources):
    payload = diagnose(resources)
    run = MagicMock(
        return_value=subprocess.CompletedProcess([], 0, json.dumps(payload), "")
    )
    env = environment()
    result = lab.run_isolated(environment=env, run_fn=run)
    assert lab.approved(result) and ("P", "OK") in result["stages"]
    args, kwargs = run.call_args
    assert args[0][0] == lab.sys.executable
    assert {key: kwargs["env"][key] for key in env} == env
    assert kwargs["input"] == kwargs["env"]["IBD_LAB_CHILD_CHALLENGE"] + "\n"
    assert kwargs["timeout"] == 45
    assert SENSITIVE not in repr(args)


def test_full_native_ensay_cannot_be_approved_by_connection_only_result(resources):
    payload = diagnose(resources)
    run = MagicMock(
        return_value=subprocess.CompletedProcess([], 0, json.dumps(payload), "")
    )
    env = environment()
    env["IBD_LAB_TIMEOUT_CONNECT_ONLY"] = "no"
    env["IBD_LAB_REQUEST_TIMEOUT_SET_AUTHORIZED"] = "yes"
    result = lab.run_isolated(environment=env, run_fn=run)
    assert result["stages"] == [("P", "FALHA")]


def test_invalid_probe_flag_cannot_silently_enable_full_mode():
    env = environment()
    env["IBD_LAB_TIMEOUT_CONNECT_ONLY"] = "typo"
    run = MagicMock()
    assert lab.run_isolated(environment=env, run_fn=run)["stages"] == [("A", "FALHA")]
    run.assert_not_called()


def test_connection_only_does_not_remove_full_mode_set_authorization(resources):
    result = diagnose(resources, connection_only=False)
    assert result["stages"] == [("A", "FALHA")]
    resources.backend.connect.assert_not_called()


def test_external_supervisor_deadline_is_still_rejection():
    run = MagicMock(
        side_effect=subprocess.TimeoutExpired("worker", 45, stderr=SENSITIVE)
    )
    result = lab.run_isolated(environment=environment(), run_fn=run)
    assert result["stages"] == [("X", "FALHA")]
    assert result["connection_only"] and not lab.approved(result)
    assert SENSITIVE not in repr(result)


def test_supervised_connection_probe_cli_cannot_claim_native_timeout(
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
    assert "resultado_consulta=conexao_confirmada" in output
    assert "timeout_nativo_confirmado=NAO" in output
    assert "encerramento=OK" in output
    assert SENSITIVE not in output


def test_worker_loads_received_environment_and_stops_after_identity(
    resources, monkeypatch, capsys
):
    monkeypatch.setattr(lab, "os", SimpleNamespace(name="nt", environ=environment()))
    monkeypatch.setattr(lab.DatabaseConfig, "from_env", lambda: config())
    monkeypatch.setattr(lab, "accept_child", lambda environment: True)
    assert lab._worker() == 0
    output = capsys.readouterr().out
    result = json.loads(output)
    assert result["connection_only"] and result["outcome"] == "conexao_confirmada"
    assert ["B2c", "OK"] in result["stages"]
    assert ["H", "OK"] in result["stages"]
    resources.cursor.execute.assert_called_once()
    lab.load_native_api.assert_not_called()
    assert SENSITIVE not in output


def test_untrusted_worker_connection_category_cannot_expose_values(resources):
    payload = diagnose(resources)
    payload["connection_failure"] = SENSITIVE
    run = MagicMock(
        return_value=subprocess.CompletedProcess([], 0, json.dumps(payload), "")
    )
    result = lab.run_isolated(environment=environment(), run_fn=run)
    assert result["stages"] == [("P", "FALHA")]
    assert SENSITIVE not in repr(result)
