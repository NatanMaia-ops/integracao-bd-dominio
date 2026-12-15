"""Testes direcionados F1-C: trava cooperativa de execução única no supervisor Windows."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
SUPERVISOR_PATH = ROOT / "scripts" / "supervise_sqlanywhere17_metadata.py"
_SPEC = importlib.util.spec_from_file_location("f1_supervisor_lock", SUPERVISOR_PATH)
supervisor = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(supervisor)


def _unique_lock_name() -> str:
    return f"Local\\IBD-F1-Test-{uuid.uuid4().hex[:12]}"


@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        "IBD-NoPrefix",
        "Global\\IBD-GlobalForbidden",
        "Local\\Other-Prefix",
        "Local\\IBD-bad/slash",
        "Local\\IBD-bad space",
        "Local\\IBD-" + "a" * 97,
        "Local\\IBD-ação",
        None,
        123,
    ],
)
def test_invalid_lock_name_rejected_before_job_or_worker(bad_name):
    with pytest.raises(ValueError):
        supervisor.SingleExecutionLock(bad_name)
    job_factory = Mock()
    popen = Mock()
    with pytest.raises(ValueError):
        supervisor.supervise(
            ["synthetic"],
            b"synthetic",
            5,
            job_factory=job_factory,
            popen=popen,
            lock_name=bad_name,
        )
    job_factory.assert_not_called()
    popen.assert_not_called()


def test_same_process_concurrent_lock_refused_and_reacquired_after_release():
    name = _unique_lock_name()
    with supervisor.SingleExecutionLock(name):
        with pytest.raises(supervisor.ConcurrentExecutionError):
            supervisor.SingleExecutionLock(name).acquire()
        # Outra thread no mesmo processo também é recusada.
        errors: list[Exception] = []

        def worker():
            try:
                supervisor.SingleExecutionLock(name).acquire()
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=worker)
        thread.start()
        thread.join(timeout=5)
        assert len(errors) == 1
        assert isinstance(errors[0], supervisor.ConcurrentExecutionError)

    # Após liberação normal, nova aquisição sucede.
    with supervisor.SingleExecutionLock(name):
        pass


def test_supervise_refuses_concurrent_execution_without_spawning_job_or_child():
    name = _unique_lock_name()
    job_factory = Mock()
    popen = Mock()
    with supervisor.SingleExecutionLock(name):
        outcome = supervisor.supervise(
            ["synthetic"],
            b"synthetic",
            5,
            job_factory=job_factory,
            popen=popen,
            lock_name=name,
        )
    assert outcome == {
        "status": "INCONCLUSIVO",
        "motivo": "execucao_concorrente",
        "total_processos": None,
        "limpeza_confirmada": True,
    }
    job_factory.assert_not_called()
    popen.assert_not_called()


def test_main_refuses_concurrent_execution_before_credentials_and_supervise(monkeypatch, capsys):
    monkeypatch.setattr(supervisor, "_hidden_console_ready", lambda: True)
    prompt = Mock(side_effect=AssertionError("não deve solicitar credenciais"))
    runner = Mock(side_effect=AssertionError("não deve executar supervise"))
    monkeypatch.setattr(supervisor.getpass, "getpass", prompt)
    monkeypatch.setattr(supervisor, "supervise", runner)

    with supervisor.SingleExecutionLock(supervisor.DEFAULT_LOCK_NAME):
        rc = supervisor.main(["--execucao-autorizada", "--modo", "shmem"])

    assert rc == 2
    assert capsys.readouterr().out.strip() == "INCONCLUSIVO: execucao_concorrente."
    prompt.assert_not_called()
    runner.assert_not_called()


def test_main_releases_lock_after_exit_and_allows_subsequent_run(monkeypatch):
    monkeypatch.setattr(supervisor, "_hidden_console_ready", lambda: True)
    monkeypatch.setattr(supervisor.getpass, "getpass", lambda _p: "synthetic")
    monkeypatch.setattr(supervisor, "supervise", lambda *a, **kw: {"motivo": "timeout"})

    assert supervisor.main(["--execucao-autorizada", "--modo", "shmem"]) == 2
    # Trava liberada após retorno de main(): nova chamada não é recusada por concorrência.
    assert supervisor.main(["--execucao-autorizada", "--modo", "shmem"]) == 2
    assert supervisor.DEFAULT_LOCK_NAME not in supervisor._ACTIVE_LOCKS


@pytest.mark.skipif(os.name != "nt", reason="Mutex nomeado CreateMutexW exige Windows")
def test_windows_cross_process_mutex_refuses_second_process_and_recovers_after_kill():
    name = _unique_lock_name()
    holder_code = (
        "import importlib.util, sys, time\n"
        f"spec = importlib.util.spec_from_file_location('s', {str(SUPERVISOR_PATH)!r})\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        f"lock = mod.SingleExecutionLock({name!r}).acquire()\n"
        "print('LOCKED', flush=True)\n"
        "time.sleep(30)\n"
    )
    python_exe = getattr(sys, "_base_executable", sys.executable)
    holder = subprocess.Popen(
        [python_exe, "-I", "-B", "-c", holder_code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        line = holder.stdout.readline().strip()
        assert line == "LOCKED"

        # Segundo processo (este processo) deve ser recusado fail-closed pelo kernel Windows.
        with pytest.raises(supervisor.ConcurrentExecutionError):
            supervisor.SingleExecutionLock(name).acquire()

        job_factory = Mock()
        popen = Mock()
        outcome = supervisor.supervise(
            ["synthetic"],
            b"synthetic",
            5,
            job_factory=job_factory,
            popen=popen,
            lock_name=name,
        )
        assert outcome["motivo"] == "execucao_concorrente"
        assert outcome["limpeza_confirmada"] is True
        job_factory.assert_not_called()
        popen.assert_not_called()

        # Simula queda abrupta do processo detentor; kernel Windows libera o mutex automaticamente.
        holder.kill()
        holder.wait(timeout=5)
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait(timeout=5)
        for stream in (holder.stdout, holder.stderr):
            if stream is not None:
                stream.close()

    # Após queda abrupta do detentor, o mutex deve ser readquirível imediatamente.
    with supervisor.SingleExecutionLock(name):
        pass


@pytest.mark.skipif(os.name != "nt", reason="Falha de CreateMutexW exige Windows")
def test_windows_mutex_creation_failure_fails_closed(monkeypatch):
    name = _unique_lock_name()

    class FakeKernel32:
        def __init__(self):
            self.CreateMutexW = Mock(return_value=0)
            self.CloseHandle = Mock(return_value=1)

    monkeypatch.setattr(supervisor, "_MUTEX_WINDLL", lambda *a, **kw: FakeKernel32())
    with pytest.raises(RuntimeError, match="trava indisponível"):
        supervisor.SingleExecutionLock(name).acquire()
    assert name not in supervisor._ACTIVE_LOCKS
