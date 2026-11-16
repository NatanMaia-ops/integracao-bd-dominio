"""Supervisores de laboratório exercitados sem conexão real."""

import importlib
import importlib.util
import io
import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

supervisor = importlib.import_module("lab_supervisor")
catalog_spec = importlib.util.spec_from_file_location(
    "lab_catalog_supervision", Path(__file__).with_name("lab_catalog.py")
)
catalog = importlib.util.module_from_spec(catalog_spec)
catalog_spec.loader.exec_module(catalog)
timeout_spec = importlib.util.spec_from_file_location(
    "lab_timeout_supervision", Path(__file__).with_name("lab_timeout.py")
)
timeout = importlib.util.module_from_spec(timeout_spec)
timeout_spec.loader.exec_module(timeout)


def environment():
    return {
        "IBD_DB_SERVER": "IBD_M32_LAB",
        "IBD_DB_NAME": "contabil_atual",
        "IBD_DB_DRIVER": "SQL Anywhere 17",
        "IBD_DB_USER": "synthetic-user",
        "IBD_DB_PASSWORD": "synthetic-secret",
        "IBD_LAB_AUTHORIZED": "yes",
        "IBD_LAB_CATALOG_RUN": "yes",
        "IBD_LAB_CATALOG_MODE": "probe",
    }


def worker_payload(*, failure=False):
    stages = [
        (code, "OK") for code in ("A", "B1", "B2", "B3", "B4", "C", "D", "T", "G", "H")
    ]
    if failure:
        stages[2] = ("B2", "FALHA")
        stages = stages[:3]
    return json.dumps({"stages": stages, "total": None})


def test_challenge_requires_parent_and_two_channels(monkeypatch):
    env, sent = supervisor.prepare_child({})
    expected_parent = int(env[supervisor.PARENT_KEY])
    monkeypatch.setattr(supervisor.os, "getppid", lambda: expected_parent)
    assert supervisor.accept_child(env, stream=io.StringIO(sent))
    assert not supervisor.accept_child({}, stream=io.StringIO(sent))
    assert not supervisor.accept_child(env, stream=io.StringIO("wrong\n"))
    assert not supervisor.accept_child(env, stream=io.StringIO(""))
    env[supervisor.PARENT_KEY] = "0"
    assert not supervisor.accept_child(env, stream=io.StringIO(sent))


@pytest.mark.parametrize("module", [catalog, timeout])
def test_direct_worker_without_challenge_never_reaches_database(
    module, monkeypatch, capsys
):
    monkeypatch.setattr(module, "accept_child", lambda *args: False)
    connect = MagicMock()
    monkeypatch.setattr(
        module, "diagnose_catalog" if module is catalog else "diagnose_timeout", connect
    )
    monkeypatch.setattr(module.sys, "argv", ["lab.py", "--worker"])
    with pytest.raises(SystemExit) as error:
        module.main()
    assert error.value.code == 1
    connect.assert_not_called()
    assert "FALHA" in capsys.readouterr().out


@pytest.mark.parametrize("module", [catalog, timeout])
@pytest.mark.parametrize("forged_environment", [False, True])
def test_real_challenge_rejects_direct_worker_before_backend(
    module, forged_environment, monkeypatch, capsys
):
    backend = MagicMock()
    monkeypatch.setattr(
        module, "diagnose_catalog" if module is catalog else "diagnose_timeout", backend
    )
    monkeypatch.setattr(module.sys, "argv", ["lab.py", "--worker"])
    monkeypatch.setattr(supervisor.sys, "stdin", io.StringIO(""))
    monkeypatch.delenv(supervisor.CHALLENGE_KEY, raising=False)
    monkeypatch.delenv(supervisor.PARENT_KEY, raising=False)
    if forged_environment:
        child_env, _ = supervisor.prepare_child({})
        monkeypatch.setenv(
            supervisor.CHALLENGE_KEY, child_env[supervisor.CHALLENGE_KEY]
        )
        monkeypatch.setenv(supervisor.PARENT_KEY, child_env[supervisor.PARENT_KEY])
        monkeypatch.setattr(
            supervisor.os,
            "getppid",
            lambda: int(child_env[supervisor.PARENT_KEY]),
        )
    with pytest.raises(SystemExit) as error:
        module.main()
    assert error.value.code == 1
    backend.assert_not_called()
    assert "FALHA" in capsys.readouterr().out


def test_catalog_real_api_requires_supervisor_and_full_mode_remains_blocked():
    config = catalog.DatabaseConfig(
        server="IBD_M32_LAB",
        database="contabil_atual",
        driver="SQL Anywhere 17",
        user="synthetic-user",
        password="synthetic-secret",
    )
    assert catalog.diagnose_catalog(config, authorized=True)["stages"] == [
        ("A", "FALHA")
    ]
    catalog._SUPERVISED_WORKER = True
    try:
        result = catalog.diagnose_catalog(
            config, authorized=True, mode="catalog", timeout_verified=True
        )
    finally:
        catalog._SUPERVISED_WORKER = False
    assert result["stages"] == [("A", "FALHA")]


def test_timeout_real_api_requires_supervisor_before_connection():
    config = timeout.DatabaseConfig(
        server="IBD_M32_LAB",
        database="contabil_atual",
        driver="SQL Anywhere 17",
        user="synthetic-user",
        password="synthetic-secret",
    )
    result = timeout.diagnose_timeout(
        config, authorized=True, expiration_authorized=True
    )
    assert result["stages"] == [("A", "FALHA")]


def test_catalog_supervisor_accepts_only_complete_matching_result():
    run = MagicMock(
        return_value=subprocess.CompletedProcess([], 0, worker_payload(), "")
    )
    result = catalog.run_isolated(environment=environment(), run_fn=run)
    assert result["stages"][-1] == ("P", "OK")
    assert catalog._approved({**result, "stages": result["stages"][:-1]})
    args, kwargs = run.call_args
    assert args[0][-1] == "--worker"
    assert kwargs["input"] == kwargs["env"][supervisor.CHALLENGE_KEY] + "\n"
    assert kwargs["timeout"] == 45 and kwargs["capture_output"]
    assert "synthetic-secret" not in repr(args)


@pytest.mark.parametrize(
    "change",
    [
        lambda env: env.pop("IBD_LAB_AUTHORIZED"),
        lambda env: env.update(IBD_DB_HOST="localhost"),
        lambda env: env.update(IBD_LAB_CATALOG_MODE="catalog"),
        lambda env: env.update(IBD_LAB_CATALOG_RUN="no"),
    ],
)
def test_catalog_preconditions_reject_before_spawning(change):
    env = environment()
    change(env)
    run = MagicMock()
    assert catalog.run_isolated(environment=env, run_fn=run)["stages"] == [
        ("A", "FALHA")
    ]
    run.assert_not_called()


@pytest.mark.parametrize(
    "returncode,payload",
    [
        (1, worker_payload()),
        (0, worker_payload(failure=True)),
        (0, "{"),
        (0, json.dumps({"stages": [["A", "OK"]], "total": None})),
        (0, json.dumps({"stages": [["A", "OK"]], "total": 1, "secret": "x"})),
    ],
)
def test_catalog_rejects_exit_disagreement_and_incomplete_protocol(returncode, payload):
    run = MagicMock(
        return_value=subprocess.CompletedProcess(
            [], returncode, payload, "private-error"
        )
    )
    result = catalog.run_isolated(environment=environment(), run_fn=run)
    assert result["stages"] == [("P", "FALHA")]
    assert "private-error" not in repr(result)


def test_catalog_connection_failure_is_controlled():
    run = MagicMock(
        return_value=subprocess.CompletedProcess(
            [], 1, worker_payload(failure=True), ""
        )
    )
    result = catalog.run_isolated(environment=environment(), run_fn=run)
    assert result["stages"] == [("A", "OK"), ("B1", "OK"), ("B2", "FALHA"), ("P", "OK")]


def test_catalog_worker_accepts_challenge_and_resets_backend_guard(monkeypatch, capsys):
    monkeypatch.setattr(catalog, "accept_child", lambda: True)
    monkeypatch.setattr(catalog.DatabaseConfig, "from_env", lambda: object())
    monkeypatch.setenv("IBD_LAB_AUTHORIZED", "yes")
    monkeypatch.setenv("IBD_LAB_CATALOG_RUN", "yes")
    monkeypatch.setenv("IBD_LAB_CATALOG_MODE", "probe")

    def diagnose(*args, **kwargs):
        assert catalog._SUPERVISED_WORKER
        assert kwargs["mode"] == "probe" and not kwargs["timeout_verified"]
        return {
            "stages": [
                (code, "OK")
                for code in ("A", "B1", "B2", "B3", "B4", "C", "D", "T", "G", "H")
            ],
            "total": None,
            "rows": [],
        }

    monkeypatch.setattr(catalog, "diagnose_catalog", diagnose)
    assert catalog._worker() == 0
    assert not catalog._SUPERVISED_WORKER
    assert catalog._approved(catalog._safe_result(capsys.readouterr().out))


def test_catalog_watchdog_forced_termination_rejects_without_cleanup_claim():
    run = MagicMock(
        side_effect=subprocess.TimeoutExpired("worker", 45, output=worker_payload())
    )
    result = catalog.run_isolated(environment=environment(), run_fn=run)
    assert result == {"stages": [("X", "FALHA")], "total": None, "rows": []}


def test_catalog_main_reports_supervised_success_and_failure(monkeypatch, capsys):
    success = catalog.run_isolated(
        environment=environment(),
        run_fn=lambda *a, **kw: subprocess.CompletedProcess(
            [], 0, worker_payload(), ""
        ),
    )
    monkeypatch.setattr(catalog.sys, "argv", ["lab_catalog.py"])
    monkeypatch.setattr(catalog, "run_isolated", lambda: success)
    with pytest.raises(SystemExit) as result:
        catalog.main()
    assert result.value.code == 0
    assert "P OK" in capsys.readouterr().out
    monkeypatch.setattr(
        catalog,
        "run_isolated",
        lambda: {"stages": [("X", "FALHA")], "total": None, "rows": []},
    )
    with pytest.raises(SystemExit) as result:
        catalog.main()
    assert result.value.code == 1
    assert "X FALHA" in capsys.readouterr().out
