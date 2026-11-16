"""Supervisores de laboratório exercitados sem conexão real."""

import ctypes
import importlib
import importlib.util
import io
import json
import os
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


def test_catalog_initial_failure_still_has_valid_process_protocol(monkeypatch, capsys):
    """Reproduce B23-C without launching a worker or accessing ODBC."""
    payload = json.dumps({"stages": [["A", "FALHA"]], "total": None})
    process = mocked_child(payload, returncode=1)
    result = catalog.run_isolated(
        environment=environment(),
        popen_fn=lambda *a, **kw: process,
        observe_fn=parent_observer,
    )
    assert result["stages"] == [("A", "FALHA"), ("P", "OK")]
    assert result["process"]["termination"] == "normal"
    assert result["process"]["exit_code"] == 1
    monkeypatch.setattr(catalog.sys, "argv", ["lab_catalog.py"])
    monkeypatch.setattr(catalog, "run_isolated", lambda: result)
    with pytest.raises(SystemExit) as error:
        catalog.main()
    assert error.value.code == 1
    output = capsys.readouterr().out
    assert output.startswith("A FALHA\nP OK\n")
    assert "synthetic-secret" not in output


@pytest.mark.parametrize("cause", ["challenge", "config", "authorization", "mode"])
def test_catalog_worker_initial_failures_never_build_connection(
    cause, monkeypatch, capsys
):
    env = environment()
    monkeypatch.setattr(catalog.os, "environ", env)
    monkeypatch.setattr(catalog, "accept_child", lambda: cause != "challenge")
    if cause == "config":
        env.pop("IBD_DB_NAME")
    elif cause == "authorization":
        env["IBD_LAB_AUTHORIZED"] = "no"
    elif cause == "mode":
        env["IBD_LAB_CATALOG_MODE"] = "catalog"
    build = MagicMock(side_effect=AssertionError("Connection construction forbidden"))
    monkeypatch.setattr(catalog, "build_connection_string", build)
    assert catalog._worker() == 1
    assert not catalog._SUPERVISED_WORKER
    assert catalog._safe_result(capsys.readouterr().out)["stages"] == [("A", "FALHA")]
    build.assert_not_called()


@pytest.mark.parametrize(
    "key,value",
    [
        (supervisor.CHALLENGE_KEY, ""),
        (supervisor.CHALLENGE_KEY, "a" * 63),
        (supervisor.CHALLENGE_KEY, "G" * 64),
        (supervisor.PARENT_KEY, ""),
        (supervisor.PARENT_KEY, "not-a-pid"),
        (supervisor.PARENT_KEY, "1" * 11),
        (supervisor.PARENT_KEY, "0"),
    ],
)
def test_challenge_invalid_environment_rejects_before_read(key, value, monkeypatch):
    env, _ = supervisor.prepare_child({})
    actual_parent = int(env[supervisor.PARENT_KEY])
    monkeypatch.setattr(supervisor.os, "getppid", lambda: actual_parent)
    env[key] = value
    stream = MagicMock()
    stream.isatty.return_value = False
    assert not supervisor.accept_child(env, stream=stream)
    stream.readline.assert_not_called()


@pytest.mark.parametrize("cause", ["tty", "read_error", "eof", "wrong", "too_long"])
def test_challenge_invalid_input_rejects(cause, monkeypatch):
    env, sent = supervisor.prepare_child({})
    monkeypatch.setattr(
        supervisor.os, "getppid", lambda: int(env[supervisor.PARENT_KEY])
    )
    stream = MagicMock()
    stream.isatty.return_value = cause == "tty"
    stream.readline.return_value = {
        "tty": sent,
        "read_error": sent,
        "eof": "",
        "wrong": ("b" if sent[0] == "a" else "a") + sent[1:],
        "too_long": sent[:-1] + "x\n",
    }[cause]
    if cause == "read_error":
        stream.readline.side_effect = OSError("synthetic-private-detail")
    assert not supervisor.accept_child(env, stream=stream)
    if cause == "tty":
        stream.readline.assert_not_called()


@pytest.mark.parametrize(
    "bypass_launcher,forged_parent", [(False, False), (True, False), (True, True)]
)
def test_real_supervisor_challenge_over_pipe_without_database_imports(
    bypass_launcher, forged_parent
):
    """Compare the old launch with the production executable selector, offline."""
    env = environment()
    if "SystemRoot" in os.environ:
        env["SystemRoot"] = os.environ["SystemRoot"]
    env["IBD_TEST_EXPECTED_PREFIX"] = sys.prefix
    env, sent = supervisor.prepare_child(env)
    if forged_parent:
        env[supervisor.PARENT_KEY] = "0"
    executable = sys.executable
    windows_venv = sys.platform == "win32" and os.path.normcase(
        sys.executable
    ) != os.path.normcase(sys._base_executable)
    if bypass_launcher:
        executable = catalog._worker_python(env)
    code = (
        "import os, sys, json, pytest; from pathlib import Path; "
        "from lab_supervisor import accept_child; "
        "from integracao_bd_dominio.config import DatabaseConfig; "
        "cfg = DatabaseConfig.from_env(); "
        "accepted = accept_child(); "
        "print(json.dumps(dict(accepted=accepted, pid=os.getpid(), "
        "ppid=os.getppid(), "
        "prefix_matches=sys.prefix == os.environ['IBD_TEST_EXPECTED_PREFIX'], "
        "dependency_matches=Path(pytest.__file__).is_relative_to(sys.prefix), "
        "configuration_matches=(cfg.server, cfg.database, cfg.driver, cfg.user, "
        "cfg.password, cfg.host) == ('IBD_M32_LAB', 'contabil_atual', "
        "'SQL Anywhere 17', 'synthetic-user', 'synthetic-secret', None)))); "
        "sys.exit(0 if accepted else 1)"
    )
    with subprocess.Popen(
        [executable, "-B", "-c", code],
        cwd=Path(__file__).parent,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    ) as process:
        try:
            if sys.platform == "win32":
                assert supervisor.observed_parent_pid(process.pid) == os.getpid()
            stdout, stderr = process.communicate(input=sent, timeout=5)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate(timeout=5)
    assert stderr == ""
    checks = json.loads(stdout)
    assert checks["prefix_matches"]
    assert checks["dependency_matches"]
    assert checks["configuration_matches"]
    if windows_venv and not bypass_launcher:
        # Popen monitors the redirector, but accept_child runs in its child.
        assert checks["pid"] != process.pid
        assert checks["ppid"] == process.pid
        assert not checks["accepted"]
        assert process.returncode == 1
    else:
        assert checks["pid"] == process.pid
        assert checks["ppid"] == os.getpid()
        assert checks["accepted"] is not forged_parent
        assert process.returncode == (1 if forged_parent else 0)


def test_windows_venv_launch_preserves_environment_and_challenge(monkeypatch, tmp_path):
    base = tmp_path / "base-python.exe"
    base.touch()
    venv = str(tmp_path / "venv" / "Scripts" / "python.exe")
    monkeypatch.setattr(catalog.sys, "platform", "win32")
    monkeypatch.setattr(catalog.sys, "executable", venv)
    monkeypatch.setattr(catalog.sys, "_base_executable", str(base))
    env = environment()
    env["__PYVENV_LAUNCHER__"] = "stale-launcher"
    original = dict(env)
    process = mocked_child()
    launch = MagicMock(return_value=process)
    result = catalog.run_isolated(
        environment=env, popen_fn=launch, observe_fn=parent_observer
    )
    assert result["stages"][-1] == ("P", "OK")
    args, kwargs = launch.call_args
    assert args[0] == [
        str(base),
        "-B",
        str(Path(catalog.__file__).resolve()),
        "--worker",
    ]
    child_env = kwargs["env"]
    assert child_env["__PYVENV_LAUNCHER__"] == venv
    assert all(child_env[key] == value for key, value in environment().items())
    assert child_env[supervisor.PARENT_KEY] == str(os.getpid())
    assert process.communicate.call_args.kwargs["input"] == (
        child_env[supervisor.CHALLENGE_KEY] + "\n"
    )
    assert env == original
    assert child_env is not env


@pytest.mark.parametrize(
    "base_state", ["absent", "none", "empty", "relative", "missing", "directory"]
)
def test_windows_missing_base_fails_before_launch(base_state, monkeypatch, tmp_path):
    monkeypatch.setattr(catalog.sys, "platform", "win32")
    if base_state == "absent":
        monkeypatch.delattr(catalog.sys, "_base_executable", raising=False)
    else:
        base = {
            "none": None,
            "empty": "",
            "relative": "python.exe",
            "missing": str(tmp_path / "missing.exe"),
            "directory": str(tmp_path),
        }[base_state]
        monkeypatch.setattr(catalog.sys, "_base_executable", base)
    launch, observe = MagicMock(), MagicMock()
    env = environment()
    original = dict(env)
    result = catalog.run_isolated(environment=env, popen_fn=launch, observe_fn=observe)
    assert result["stages"] == [("P", "FALHA")]
    assert result["process"] is None
    assert env == original
    launch.assert_not_called()
    observe.assert_not_called()


def test_windows_base_interpreter_clears_stale_launcher(monkeypatch, tmp_path):
    base = tmp_path / "python.exe"
    base.touch()
    monkeypatch.setattr(catalog.sys, "platform", "win32")
    monkeypatch.setattr(catalog.sys, "executable", str(base))
    monkeypatch.setattr(catalog.sys, "_base_executable", str(base))
    env = {"__PYVENV_LAUNCHER__": "stale-launcher"}
    assert catalog._worker_python(env) == str(base)
    assert "__PYVENV_LAUNCHER__" not in env


def test_non_windows_selection_does_not_require_base(monkeypatch):
    monkeypatch.setattr(catalog.sys, "platform", "linux")
    monkeypatch.delattr(catalog.sys, "_base_executable", raising=False)
    env = environment()
    original = dict(env)
    assert catalog._worker_python(env) == sys.executable
    assert env == original


@pytest.mark.parametrize("error", [FileNotFoundError, PermissionError, OSError])
def test_catalog_launch_error_is_masked_without_retry(error):
    launch = MagicMock(side_effect=error("PWD=synthetic-secret"))
    observe = MagicMock()
    result = catalog.run_isolated(
        environment=environment(), popen_fn=launch, observe_fn=observe
    )
    assert result["stages"] == [("P", "FALHA")]
    assert result["process"] is None
    assert "synthetic-secret" not in repr(result)
    launch.assert_called_once()
    observe.assert_not_called()


def test_catalog_worker_startup_failure_is_not_protocol_success():
    process = mocked_child("", returncode=1)
    process.communicate.return_value = ("", "PWD=synthetic-secret")
    result = catalog.run_isolated(
        environment=environment(),
        popen_fn=lambda *a, **kw: process,
        observe_fn=parent_observer,
    )
    assert result["stages"] == [("P", "FALHA")]
    assert result["process"]["exit_code"] == 1
    assert result["process"]["termination"] == "normal"
    assert "synthetic-secret" not in repr(result)
