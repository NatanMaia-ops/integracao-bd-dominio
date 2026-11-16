"""Supervisores de laboratório exercitados sem conexão real."""

import ctypes
import importlib
import importlib.util
import io
import json
import subprocess
import sys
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


def mocked_child(payload=None, *, returncode=0):
    process = MagicMock()
    process.pid = 4242
    process.poll.return_value = None
    process.returncode = returncode
    process.communicate.return_value = (
        worker_payload() if payload is None else payload,
        "",
    )
    return process


def parent_observer(_pid):
    return catalog.os.getpid()


def test_windows_pid_observer_reads_kernel_snapshot_without_command_line(monkeypatch):
    kernel = MagicMock()
    kernel.CreateToolhelp32Snapshot.return_value = 123

    def first(_handle, pointer):
        entry = ctypes.cast(pointer, ctypes.POINTER(supervisor._ProcessEntry)).contents
        entry.th32ProcessID = 4242
        entry.th32ParentProcessID = 77
        return True

    kernel.Process32FirstW.side_effect = first
    kernel.CloseHandle.return_value = True
    monkeypatch.setattr(supervisor.sys, "platform", "win32")
    monkeypatch.setattr(
        supervisor.ctypes, "WinDLL", lambda *a, **kw: kernel, raising=False
    )
    assert supervisor.observed_parent_pid(4242) == 77
    kernel.CloseHandle.assert_called_once_with(123)


@pytest.mark.skipif(sys.platform != "win32", reason="Layout WinAPI somente no Windows")
def test_windows_process_entry_layout_matches_native_abi():
    is_64_bit = ctypes.sizeof(ctypes.c_void_p) == 8
    assert ctypes.sizeof(supervisor._ProcessEntry) == (568 if is_64_bit else 556)
    assert supervisor._ProcessEntry.szExeFile.offset == (44 if is_64_bit else 36)


def test_windows_pid_observer_failure_closes_snapshot(monkeypatch):
    kernel = MagicMock()
    kernel.CreateToolhelp32Snapshot.return_value = 123
    kernel.Process32FirstW.return_value = False
    kernel.CloseHandle.return_value = True
    monkeypatch.setattr(supervisor.sys, "platform", "win32")
    monkeypatch.setattr(
        supervisor.ctypes, "WinDLL", lambda *a, **kw: kernel, raising=False
    )
    with pytest.raises(RuntimeError, match="Processo filho"):
        supervisor.observed_parent_pid(4242)
    kernel.CloseHandle.assert_called_once_with(123)


def test_windows_pid_observer_rejects_failed_close(monkeypatch):
    kernel = MagicMock()
    kernel.CreateToolhelp32Snapshot.return_value = 123

    def first(_handle, pointer):
        entry = ctypes.cast(pointer, ctypes.POINTER(supervisor._ProcessEntry)).contents
        entry.th32ProcessID = 4242
        entry.th32ParentProcessID = 77
        return True

    kernel.Process32FirstW.side_effect = first
    kernel.CloseHandle.return_value = False
    monkeypatch.setattr(supervisor.sys, "platform", "win32")
    monkeypatch.setattr(
        supervisor.ctypes, "WinDLL", lambda *a, **kw: kernel, raising=False
    )
    with pytest.raises(RuntimeError, match="fechar observação"):
        supervisor.observed_parent_pid(4242)


def test_non_windows_observer_fails_before_loading_kernel(monkeypatch):
    loader = MagicMock()
    monkeypatch.setattr(supervisor.sys, "platform", "linux")
    monkeypatch.setattr(supervisor.ctypes, "WinDLL", loader, raising=False)
    with pytest.raises(RuntimeError, match="indisponível"):
        supervisor.observed_parent_pid(4242)
    loader.assert_not_called()


def test_catalog_supervisor_accepts_only_complete_matching_result():
    process = mocked_child()
    launch = MagicMock(return_value=process)
    result = catalog.run_isolated(
        environment=environment(), popen_fn=launch, observe_fn=parent_observer
    )
    assert result["stages"][-1] == ("P", "OK")
    assert result["process"] == {
        "parent_pid": catalog.os.getpid(),
        "child_pid": 4242,
        "observed_parent_pid": catalog.os.getpid(),
        "exit_code": 0,
        "termination": "normal",
        "elapsed_s": pytest.approx(result["process"]["elapsed_s"]),
    }
    assert catalog._approved({**result, "stages": result["stages"][:-1]})
    args, kwargs = launch.call_args
    assert args[0][-1] == "--worker"
    assert kwargs["stdin"] == subprocess.PIPE
    assert kwargs["stdout"] == subprocess.PIPE
    assert kwargs["stderr"] == subprocess.PIPE
    assert process.communicate.call_args.kwargs["input"] == (
        kwargs["env"][supervisor.CHALLENGE_KEY] + "\n"
    )
    assert process.communicate.call_args.kwargs["timeout"] <= 45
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
    launch = MagicMock()
    assert catalog.run_isolated(environment=env, popen_fn=launch)["stages"] == [
        ("A", "FALHA")
    ]
    launch.assert_not_called()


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
    process = mocked_child(payload, returncode=returncode)
    result = catalog.run_isolated(
        environment=environment(),
        popen_fn=lambda *a, **kw: process,
        observe_fn=parent_observer,
    )
    assert result["stages"] == [("P", "FALHA")]
    assert result["process"]["termination"] == "normal"
    assert "secret" not in repr(result)


def test_catalog_connection_failure_is_controlled():
    process = mocked_child(worker_payload(failure=True), returncode=1)
    result = catalog.run_isolated(
        environment=environment(),
        popen_fn=lambda *a, **kw: process,
        observe_fn=parent_observer,
    )
    assert result["stages"] == [("A", "OK"), ("B1", "OK"), ("B2", "FALHA"), ("P", "OK")]
    assert result["process"]["exit_code"] == 1


def test_catalog_parent_relation_failure_never_releases_child():
    process = mocked_child()
    process.poll.return_value = 9
    result = catalog.run_isolated(
        environment=environment(),
        popen_fn=lambda *a, **kw: process,
        observe_fn=lambda _pid: 7,
    )
    assert result["stages"] == [("P", "FALHA")]
    assert result["process"]["observed_parent_pid"] == 7
    assert result["process"]["termination"] == "forced"
    assert process.communicate.call_args.kwargs.get("input") is None
    process.kill.assert_called_once()


def test_catalog_observation_failure_never_releases_child():
    process = mocked_child()
    process.poll.return_value = 9

    def unavailable(_pid):
        raise OSError("private path")

    result = catalog.run_isolated(
        environment=environment(),
        popen_fn=lambda *a, **kw: process,
        observe_fn=unavailable,
    )
    assert result["stages"] == [("P", "FALHA")]
    assert result["process"]["observed_parent_pid"] is None
    assert "private path" not in repr(result)
    process.kill.assert_called_once()


def test_catalog_exited_child_rejects_even_if_pid_reused_with_matching_parent():
    process = mocked_child()
    process.poll.return_value = 1
    result = catalog.run_isolated(
        environment=environment(),
        popen_fn=lambda *a, **kw: process,
        observe_fn=parent_observer,
    )
    assert result["stages"] == [("P", "FALHA")]
    assert process.communicate.call_args.kwargs.get("input") is None
    process.kill.assert_not_called()


def test_catalog_non_windows_monitoring_fails_closed(monkeypatch):
    process = mocked_child()
    process.poll.return_value = 9
    monkeypatch.setattr(supervisor.sys, "platform", "linux")
    result = catalog.run_isolated(
        environment=environment(),
        popen_fn=lambda *a, **kw: process,
    )
    assert result["stages"] == [("P", "FALHA")]
    assert result["process"]["observed_parent_pid"] is None
    assert process.communicate.call_args.kwargs.get("input") is None
    process.kill.assert_called_once()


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
    process = mocked_child()
    process.communicate.side_effect = [
        subprocess.TimeoutExpired("worker", 45, output=worker_payload()),
        ("", ""),
    ]
    process.poll.side_effect = [None, 9, 9]
    result = catalog.run_isolated(
        environment=environment(),
        popen_fn=lambda *a, **kw: process,
        observe_fn=parent_observer,
    )
    assert result["stages"] == [("X", "FALHA")]
    assert result["process"]["termination"] == "forced"
    process.kill.assert_called_once()


def test_catalog_forced_termination_unconfirmed_if_kill_fails():
    process = mocked_child()
    process.communicate.side_effect = subprocess.TimeoutExpired("worker", 45)
    process.kill.side_effect = OSError("private")
    result = catalog.run_isolated(
        environment=environment(),
        popen_fn=lambda *a, **kw: process,
        observe_fn=parent_observer,
    )
    assert result["stages"] == [("X", "FALHA")]
    assert result["process"]["termination"] == "unconfirmed"
    assert "private" not in repr(result)


def test_catalog_main_reports_supervised_success_and_failure(monkeypatch, capsys):
    process = mocked_child()
    success = catalog.run_isolated(
        environment=environment(),
        popen_fn=lambda *a, **kw: process,
        observe_fn=parent_observer,
    )
    monkeypatch.setattr(catalog.sys, "argv", ["lab_catalog.py"])
    monkeypatch.setattr(catalog, "run_isolated", lambda: success)
    with pytest.raises(SystemExit) as result:
        catalog.main()
    assert result.value.code == 0
    output = capsys.readouterr().out
    assert "P OK" in output
    assert "parent_pid=" in output and "child_pid=4242" in output
    assert "termination=normal" in output
    monkeypatch.setattr(
        catalog,
        "run_isolated",
        lambda: {"stages": [("X", "FALHA")], "total": None, "rows": []},
    )
    with pytest.raises(SystemExit) as result:
        catalog.main()
    assert result.value.code == 1
    assert "X FALHA" in capsys.readouterr().out
