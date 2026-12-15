import importlib.util
import os
import subprocess
import sys
import time
import warnings
from pathlib import Path
from unittest.mock import Mock

import pytest

PATH = Path(__file__).resolve().parents[1] / "scripts" / "supervise_sqlanywhere17_metadata.py"
spec = importlib.util.spec_from_file_location("metadata_supervisor", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def command(code):
    return [sys.executable, "-I", "-c", "import sys; sys.stdin.buffer.read(); " + code]


@pytest.mark.skipif(os.name != "nt", reason="Job Object exige Windows")
def test_real_child_success_and_failure():
    result = module.supervise(command("print('safe')"), b"synthetic", 10)
    assert result["motivo"] == "concluido"
    assert result["exit_code"] == 0
    assert result["limpeza_confirmada"]
    failed = module.supervise(command("print('fixture_secret'); print('fixture_secret', file=sys.stderr); sys.exit(7)"), b"synthetic", 10)
    assert failed["status"] == "INCONCLUSIVO"
    assert failed["motivo"] == "processo_ou_saida_invalida"
    assert failed["limpeza_confirmada"]
    assert "fixture_secret" not in repr(failed)


@pytest.mark.skipif(os.name != "nt", reason="Job Object exige Windows")
def test_timeout_terminates_child_and_descendant():
    child_code = "import time; time.sleep(60)"
    body = ("import subprocess,time; "
            f"subprocess.Popen([sys.executable,'-c',{child_code!r}]); "
            "time.sleep(60)")
    result = module.supervise(command(body), b"synthetic", 2)
    assert result["motivo"] == "timeout"
    assert result["status"] == "INCONCLUSIVO"
    assert result["total_processos"] >= 2
    assert result["limpeza_confirmada"] is True
    assert "output" not in result


@pytest.mark.skipif(os.name != "nt", reason="Job Object exige Windows")
def test_finished_parent_with_live_helper_is_not_approved():
    child_code = "import time; time.sleep(60)"
    body = ("import subprocess; "
            f"subprocess.Popen([sys.executable,'-c',{child_code!r}], "
            "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
            "print('partial')")
    result = module.supervise(command(body), b"synthetic", 10)
    assert result["motivo"] == "auxiliares_ativos"
    assert result["total_processos"] >= 2 and result["limpeza_confirmada"]
    assert "output" not in result


@pytest.mark.skipif(os.name != "nt", reason="Job Object exige Windows")
def test_unrelated_synthetic_process_is_not_terminated():
    sentinel = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(30)"],
                                creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        result = module.supervise(command("import time; time.sleep(30)"), b"synthetic", 1)
        assert result["motivo"] == "timeout" and result["limpeza_confirmada"]
        assert sentinel.poll() is None
    finally:
        sentinel.terminate()
        sentinel.wait(timeout=5)


def test_cancel_interrupts_and_terminates_job():
    class FakeJob:
        def __init__(self):
            self.active, self.stops = 1, 0
        def assign(self, _process): pass
        def counts(self): return 2, self.active
        def terminate(self): self.stops += 1; self.active = 0
        def close(self): pass
    job = FakeJob()
    process = Mock()
    def cancelled(*_args): raise KeyboardInterrupt
    result = module.supervise(["synthetic"], b"synthetic", 3,
                              job_factory=lambda: job, popen=lambda *_a, **_kw: process,
                              resume=lambda _process: None, exchange=cancelled)
    assert result["motivo"] == "cancelado"
    assert result["status"] == "INCONCLUSIVO"
    assert job.stops == 1 and result["limpeza_confirmada"]


def test_job_assignment_failure_never_sends_secrets():
    class FakeJob:
        def assign(self, _process): raise RuntimeError("private")
        def counts(self): return 0, 0
        def close(self): pass
    process = Mock()
    process.poll.return_value = None
    resume = Mock()
    exchange = Mock()
    result = module.supervise(["synthetic"], b"secret", 3,
                              job_factory=FakeJob, popen=lambda *_a, **_kw: process,
                              resume=resume, exchange=exchange)
    process.kill.assert_called_once()
    resume.assert_not_called()
    exchange.assert_not_called()
    assert "secret" not in repr(result)
    assert result["motivo"] == "falha_supervisao"


def test_cleanup_failure_blocks_result():
    class FakeJob:
        def assign(self, _process): pass
        def counts(self): return 1, 1
        def terminate(self): raise RuntimeError("private")
        def close(self): pass
    process = Mock()
    process.returncode = 0
    result = module.supervise(["synthetic"], b"secret", 3,
                              job_factory=FakeJob, popen=lambda *_a, **_kw: process,
                              resume=lambda _process: None, exchange=lambda *_args: b"candidate")
    assert result["motivo"] == "limpeza_nao_confirmada"
    assert result["status"] == "INCONCLUSIVO" and "output" not in result


def test_invalid_timeout_rejected():
    for value in (0, 601, True, "3", float("nan")):
        with pytest.raises(ValueError):
            module.supervise(["synthetic"], b"", value)


def test_report_rejects_untrusted_fields():
    verifier = module._load_verifier()
    with pytest.raises(ValueError):
        module._validate_report({"tabelas": {}, "relacionamentos": {}, "secret": "value"}, verifier)


def test_report_rejects_secret_in_nested_fields():
    verifier = module._load_verifier()
    report = {"tabelas": {name: {"estado": "INCONCLUSIVO", "motivo": "tabela_nao_confirmada"}
                           for name in verifier.EXPECTED},
              "relacionamentos": {name: "INCONCLUSIVO" for name in verifier.RELATIONS}}
    assert module._validate_report(report, verifier) == 2
    report["tabelas"]["geempre"]["motivo"] = "fixture_secret"
    with pytest.raises(ValueError):
        module._validate_report(report, verifier)


def test_parent_rejects_untrusted_output(monkeypatch, capsys):
    if os.name != "nt":
        pytest.skip("entrada operacional apenas no Windows")
    monkeypatch.setattr(module.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(module, "_hidden_console_ready", lambda: True)
    monkeypatch.setattr(module.getpass, "getpass", lambda _prompt: "fixture_secret")
    payload = b'{"tabelas":{},"relacionamentos":{},"fixture_secret":"value"}'
    monkeypatch.setattr(module, "supervise", lambda *_a, **_kw: {
        "motivo": "concluido", "exit_code": 0, "output": payload,
        "limpeza_confirmada": True,
    })
    assert module.main(["--execucao-autorizada"]) == 2
    captured = capsys.readouterr()
    assert "fixture_secret" not in captured.out + captured.err


def test_parent_rejects_truncated_report(monkeypatch, capsys):
    monkeypatch.setattr(module, "_hidden_console_ready", lambda: True)
    monkeypatch.setattr(module.getpass, "getpass", lambda _prompt: "synthetic")
    monkeypatch.setattr(module, "supervise", lambda *_a, **_kw: {
        "motivo": "concluido", "exit_code": 0,
        "output": b'{"tabelas":', "limpeza_confirmada": True,
    })
    assert module.main(["--execucao-autorizada"]) == 2
    assert "INCONCLUSIVO" in capsys.readouterr().out


def test_parent_sends_explicit_shmem_without_tls_fields(monkeypatch):
    import json
    monkeypatch.setattr(module, "_hidden_console_ready", lambda: True)
    monkeypatch.setattr(module.getpass, "getpass", lambda _prompt: "synthetic")
    captured = []
    def fake_supervise(_command, payload, _timeout):
        captured.append(json.loads(payload))
        return {"motivo": "timeout"}
    monkeypatch.setattr(module, "supervise", fake_supervise)
    assert module.main(["--execucao-autorizada", "--modo", "shmem"]) == 2
    assert set(captured[0]) == set(module.SHMEM_FIELDS) | {"mode"}
    assert captured[0]["mode"] == "shmem"


def test_worker_rejects_shmem_with_tls_field_before_driver(monkeypatch):
    import io
    import json
    values = {field: "synthetic" for field in module.SHMEM_FIELDS}
    values.update(mode="shmem", host="conflict")
    monkeypatch.setattr(module.sys, "stdin", type("Input", (), {"buffer": io.BytesIO(json.dumps(values).encode())})())
    loader = Mock()
    monkeypatch.setattr(module, "_load_verifier", loader)
    assert module._worker() == 2
    loader.assert_not_called()


@pytest.mark.skipif(os.name != "nt", reason="Job Object exige Windows")
def test_real_worker_with_invalid_input_cannot_approve():
    result = module.supervise([sys.executable, "-I", str(PATH), "--worker"], b"{}", 10)
    assert result["limpeza_confirmada"]
    assert result["motivo"] == "concluido" and result["exit_code"] == 2
    assert result["output"].strip() == b'{"status": "INCONCLUSIVO", "motivo": "entrada_invalida"}'


@pytest.mark.parametrize("failure, expected", [
    ("before", "preparacao_inicial_falhou"),
    ("connect", "tentativa_de_conexao"),
    ("after", "apos_retorno_da_conexao"),
])
def test_worker_reports_sanitized_stage(monkeypatch, capsys, failure, expected):
    import io
    import json
    import types
    values = {field: "fixture_secret" for field in module.SHMEM_FIELDS}
    values["mode"] = "shmem"
    monkeypatch.setattr(module.sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(json.dumps(values).encode())))
    def fake_connect(*_args, **_kwargs):
        if failure == "connect":
            raise RuntimeError("fixture_secret")
        return object()
    def fake_run(connect, **_kwargs):
        if failure != "before":
            connect("fixture_secret")
        raise RuntimeError("fixture_secret")
    monkeypatch.setitem(sys.modules, "pyodbc", types.SimpleNamespace(connect=fake_connect))
    monkeypatch.setattr(module, "_load_verifier", lambda: types.SimpleNamespace(run_shmem=fake_run))
    assert module._worker() == 2
    out = capsys.readouterr()
    assert json.loads(out.out) == {"status": "INCONCLUSIVO", "motivo": expected}
    assert "fixture_secret" not in out.out + out.err


@pytest.mark.parametrize("field,value,expected", [
    ("server", "invalid;", "server_invalido"),
    ("database", "invalid;", "database_invalido"),
    ("environment", "set", "sqlconnect_configurado"),
    ("file_identity", "", "file_identity_ausente"),
    ("uid", "other", "uid_invalido"),
    ("pwd", "", "senha_vazia"),
    ("unexpected", "set", "preparacao_inicial_falhou"),
])
def test_shmem_preconnection_codes_through_worker_and_parent(monkeypatch, capsys, field, value, expected):
    import io
    import json
    import types
    verifier = module._load_verifier()
    values = dict(server="engine", database="banco", file_identity="synthetic_path", uid="EXTERNO", pwd="fixture_secret", mode="shmem")
    monkeypatch.delenv("SQLCONNECT", raising=False)
    if field == "environment":
        monkeypatch.setenv("SQLCONNECT", "fixture_secret")
    elif field == "unexpected":
        def fail(*_args, **_kwargs):
            raise RuntimeError("fixture_secret")
        monkeypatch.setattr(verifier, "_token", fail)
    else:
        values[field] = value
    monkeypatch.setattr(module.sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(json.dumps(values).encode())))
    connect = Mock(side_effect=AssertionError("connection must not be called"))
    monkeypatch.setitem(sys.modules, "pyodbc", types.SimpleNamespace(connect=connect))
    monkeypatch.setattr(module, "_load_verifier", lambda: verifier)
    assert module._worker() == 2
    output = capsys.readouterr().out
    assert json.loads(output) == {"status": "INCONCLUSIVO", "motivo": expected}
    connect.assert_not_called()
    monkeypatch.setattr(module, "_hidden_console_ready", lambda: True)
    monkeypatch.setattr(module.getpass, "getpass", lambda _prompt: "fixture_secret")
    monkeypatch.setattr(module, "supervise", lambda *_args: {"motivo": "concluido", "exit_code": 2, "output": output.encode()})
    assert module.main(["--execucao-autorizada", "--modo", "shmem"]) == 2
    reported = capsys.readouterr()
    assert reported.out.strip() == "INCONCLUSIVO: " + expected + "."
    assert "fixture_secret" not in reported.out + reported.err


def test_parent_only_accepts_known_sanitized_failure(monkeypatch, capsys):
    import json
    monkeypatch.setattr(module, "_hidden_console_ready", lambda: True)
    monkeypatch.setattr(module.getpass, "getpass", lambda _prompt: "fixture_secret")
    data = {"status": "INCONCLUSIVO", "motivo": "tentativa_de_conexao"}
    def fake_supervise(*_args):
        return {"motivo": "concluido", "exit_code": 2, "output": json.dumps(data).encode(), "limpeza_confirmada": True}
    monkeypatch.setattr(module, "supervise", fake_supervise)
    assert module.main(["--execucao-autorizada", "--modo", "shmem"]) == 2
    assert "tentativa_de_conexao" in capsys.readouterr().out
    data["motivo"] = "fixture_secret"
    assert module.main(["--execucao-autorizada", "--modo", "shmem"]) == 2
    assert "fixture_secret" not in capsys.readouterr().out


def test_semantic_parent_validates_contract_and_inputs(monkeypatch, capsys):
    import json
    monkeypatch.setattr(module, "_hidden_console_ready", lambda: True)
    monkeypatch.setattr(module.getpass, "getpass", lambda _prompt: "synthetic")
    report = {"catalogo": {"tabela": "presente", "i_afastamentos": "compativel", "descricao": "compativel", "company_id": "incompativel"}, "codigos": {"estado": "executada_com_resultados", "linhas": [[9, 3, 1]]}, "vigencias": {"estado": "executada_com_resultados", "linhas": [[0, 1]]}}
    supervise = Mock(side_effect=lambda *_args: {"motivo": "concluido", "exit_code": 0, "output": json.dumps(report).encode()})
    monkeypatch.setattr(module, "supervise", supervise)
    args = ["--execucao-autorizada", "--modo", "semantico", "--empresa", "17", "--data-base", "2026-01-15"]
    assert module.main(args) == 0
    assert json.loads(capsys.readouterr().out) == report
    report["extra"] = "fixture_secret"
    assert module.main(args) == 2
    assert "fixture_secret" not in capsys.readouterr().out
    supervise.reset_mock()
    assert module.main(args[:-1] + ["2026-02-30"]) == 2
    supervise.assert_not_called()


def test_semantic_worker_validates_before_connect(monkeypatch, capsys):
    import io
    import json
    import types
    values = {field: "synthetic" for field in module.SHMEM_FIELDS}
    values.update(mode="semantico", empresa="0", data_base="2026-01-15")
    monkeypatch.setattr(module.sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(json.dumps(values).encode())))
    connect = Mock()
    monkeypatch.setitem(sys.modules, "pyodbc", types.SimpleNamespace(connect=connect))
    assert module._worker() == 2
    connect.assert_not_called()
    assert json.loads(capsys.readouterr().out)["motivo"] == "entrada_invalida"


def test_companies_parent_filters_output_and_invalid_cursor(monkeypatch, capsys):
    import json
    monkeypatch.setattr(module, "_hidden_console_ready", lambda: True)
    monkeypatch.setattr(module.getpass, "getpass", lambda _prompt: "synthetic")
    report = {"codigos": [1, 2], "proximo": None}
    supervise = Mock(side_effect=lambda *_args: {"motivo": "concluido", "exit_code": 0, "output": json.dumps(report).encode()})
    monkeypatch.setattr(module, "supervise", supervise)
    args = ["--execucao-autorizada", "--modo", "listar-empresas"]
    assert module.main(args) == 0
    assert json.loads(capsys.readouterr().out) == report
    report["nome"] = "fixture_secret"
    assert module.main(args) == 2
    assert "fixture_secret" not in capsys.readouterr().out
    supervise.reset_mock()
    assert module.main(args + ["--apos", "-2"]) == 2
    supervise.assert_not_called()


def test_worker_and_parent_report_cleanup_without_sensitive_values(monkeypatch, capsys):
    import io
    import json
    import types
    verifier = module._load_verifier()
    values = {field: "fixture_secret" for field in module.SHMEM_FIELDS}
    values["mode"] = "shmem"
    monkeypatch.setattr(module.sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(json.dumps(values).encode())))
    monkeypatch.setitem(sys.modules, "pyodbc", types.SimpleNamespace(connect=lambda *_a, **_k: object()))
    def fake_run(connect, **_kwargs):
        connect()
        raise verifier.ShmemFailure("usuario_divergente", ("rollback_falhou",))
    monkeypatch.setattr(verifier, "run_shmem", fake_run)
    monkeypatch.setattr(module, "_load_verifier", lambda: verifier)
    assert module._worker() == 2
    output = capsys.readouterr().out
    assert json.loads(output) == {"status": "INCONCLUSIVO", "motivo": "usuario_divergente", "limpeza": ["rollback_falhou"]}
    assert "fixture_secret" not in output
    monkeypatch.setattr(module, "_hidden_console_ready", lambda: True)
    monkeypatch.setattr(module.getpass, "getpass", lambda _prompt: "fixture_secret")
    monkeypatch.setattr(module, "supervise", lambda *_a: {"motivo": "concluido", "exit_code": 2, "output": output.encode(), "limpeza_confirmada": True})
    assert module.main(["--execucao-autorizada", "--modo", "shmem"]) == 2
    reported = capsys.readouterr().out
    assert "usuario_divergente" in reported and "rollback_falhou" in reported
    assert "fixture_secret" not in reported


@pytest.mark.skipif(os.name != "nt", reason="Criação suspensa exige Windows")
def test_worker_cannot_execute_before_job_assignment_and_resume(tmp_path):
    marker = tmp_path / "started"
    command = [sys.executable, "-I", "-c", f"from pathlib import Path; Path({str(marker)!r}).write_text('started')"]
    job = module.Job()
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               creationflags=module.CREATE_SUSPENDED | subprocess.CREATE_NO_WINDOW)
    assigned = False
    try:
        time.sleep(0.2)
        assert process.poll() is None and not marker.exists()
        job.assign(process)
        assigned = True
        time.sleep(0.2)
        assert process.poll() is None and not marker.exists()
        module._resume_primary_thread(process)
        process.communicate(timeout=10)
        assert process.returncode == 0 and marker.read_text() == "started"
    finally:
        if process.poll() is None:
            if assigned: job.terminate()
            else: process.kill()
            process.wait(timeout=5)
        job.close()


def test_resume_failure_terminates_job_before_pipe_write():
    class FakeJob:
        def __init__(self): self.active, self.stops = 1, 0
        def assign(self, _process): pass
        def counts(self): return 1, self.active
        def terminate(self): self.stops += 1; self.active = 0
        def close(self): pass
    job, process = FakeJob(), Mock()
    def fail(_process): raise OSError("synthetic")
    exchange = Mock()
    result = module.supervise(["synthetic"], b"fixture_secret", 3,
                              job_factory=lambda: job, popen=lambda *_a, **_kw: process,
                              resume=fail, exchange=exchange)
    assert result["motivo"] == "falha_supervisao" and job.stops == 1
    exchange.assert_not_called()


@pytest.mark.skipif(os.name != "nt", reason="Criação suspensa exige Windows")
def test_real_resume_failure_does_not_execute_worker(tmp_path):
    marker = tmp_path / "must-not-exist"
    child = [sys.executable, "-I", "-c", f"from pathlib import Path; Path({str(marker)!r}).touch()"]
    def fail(_process): raise OSError("synthetic")
    result = module.supervise(child, b"synthetic", 5, resume=fail)
    assert result["motivo"] == "falha_supervisao"
    assert result["limpeza_confirmada"] and not marker.exists()


def test_suspended_creation_is_assigned_before_resume_and_exchange():
    events = []
    class FakeJob:
        def assign(self, _process): events.append("assign")
        def counts(self): return 1, 0
        def close(self): events.append("close")
    process = Mock()
    process.returncode = 0
    def create(_command, **kwargs):
        assert kwargs["creationflags"] & module.CREATE_SUSPENDED
        events.append("create")
        return process
    def resume(_process): events.append("resume")
    def exchange(_process, _payload, _deadline):
        events.append("exchange")
        return b"{}"
    result = module.supervise(["synthetic"], b"synthetic", 3,
                              job_factory=FakeJob, popen=create, resume=resume, exchange=exchange)
    assert events[:4] == ["create", "assign", "resume", "exchange"]
    assert result["motivo"] == "concluido"


def test_no_hidden_console_blocks_before_input(monkeypatch, capsys):
    monkeypatch.setattr(module, "_hidden_console_ready", lambda: False)
    prompt = Mock()
    monkeypatch.setattr(module.getpass, "getpass", prompt)
    assert module.main(["--execucao-autorizada"]) == 2
    prompt.assert_not_called()
    assert "INCONCLUSIVO" in capsys.readouterr().out


def test_redirected_input_is_not_trusted(monkeypatch):
    fake = Mock()
    fake.isatty.return_value = True
    monkeypatch.setattr(module.sys, "stdin", fake)
    assert module._hidden_console_ready() is False


def test_getpass_fallback_warning_fails_before_supervision(monkeypatch, capsys):
    monkeypatch.setattr(module, "_hidden_console_ready", lambda: True)
    def unsafe(_prompt):
        warnings.warn("echo may be enabled", module.getpass.GetPassWarning)
        pytest.fail("fallback should be interrupted")
    monkeypatch.setattr(module.getpass, "getpass", unsafe)
    supervisor = Mock()
    monkeypatch.setattr(module, "supervise", supervisor)
    assert module.main(["--execucao-autorizada"]) == 2
    supervisor.assert_not_called()
    assert "INCONCLUSIVO" in capsys.readouterr().out


def test_getpass_error_never_starts_worker(monkeypatch, capsys):
    monkeypatch.setattr(module, "_hidden_console_ready", lambda: True)
    prompt = Mock(side_effect=OSError("fixture_secret"))
    monkeypatch.setattr(module.getpass, "getpass", prompt)
    supervisor = Mock()
    monkeypatch.setattr(module, "supervise", supervisor)
    assert module.main(["--execucao-autorizada"]) == 2
    supervisor.assert_not_called()
    assert "fixture_secret" not in capsys.readouterr().out


@pytest.mark.skipif(os.name != "nt", reason="Job Object exige Windows")
@pytest.mark.parametrize("target", ["stdout", "stderr"])
def test_output_limit_stops_worker_without_approval(target):
    body = f"sys.{target}.buffer.write(b'x' * ({module.MAX_OUTPUT} + 8192)); sys.{target}.flush()"
    result = module.supervise(command(body), b"synthetic", 10)
    assert result["status"] == "INCONCLUSIVO"
    assert result["motivo"] == "processo_ou_saida_invalida"
    assert result["limpeza_confirmada"] and "output" not in result
