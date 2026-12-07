"""Testes sinteticos locais para D2.16-D (JOB_OBJECT_LIMIT_JOB_MEMORY no supervisor Windows).

Comprova exclusivamente em laboratorio sintetico local:
- configuracao explicita e validada sem presumir valor para o RA-SERVIDOR;
- aplicacao real de JOB_OBJECT_LIMIT_JOB_MEMORY e confirmacao no kernel;
- falha controlada ao atingir o teto, sem gravacao nem publicacao de snapshot incompleto
  e preservando o ultimo snapshot valido na cadeia A1 completa;
- recusa fail-closed caso a configuracao ou confirmacao do limite falhe.
"""

from __future__ import annotations

import ctypes
import importlib.util
import json
import os
import sqlite3
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from integracao_bd_dominio import sync
from integracao_bd_dominio.stored_data import StoredSource
from test_d216b_a1_synthetic_poc import (
    SYNTH_DB_SECRET,
    SYNTH_HMAC_HEX,
    WORKER_SCRIPT,
    _make_prompt,
    _seed_dataset_v1,
    _seed_dataset_v2,
    _sqlite_integrity_ok,
    tls_persistent_receiver,
)
from test_h044_supervised_isolated import private_destination, storage

ROOT = Path(__file__).resolve().parents[1]
SUPERVISOR_PATH = ROOT / "scripts" / "supervise_sqlanywhere17_metadata.py"
_SPEC = importlib.util.spec_from_file_location("d216d_supervisor", SUPERVISOR_PATH)
supervisor = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(supervisor)

MIB = 1024 * 1024


def _child_cmd(code: str) -> list[str]:
    return [sys.executable, "-I", "-B", "-c", "import sys\nsys.stdin.buffer.read()\n" + code]


@pytest.mark.parametrize(
    "bad_bytes",
    [
        0,
        -1,
        True,
        False,
        "128",
        128.0,
        (supervisor.MIN_JOB_MEMORY_MB - 1) * MIB,
        (supervisor.MAX_JOB_MEMORY_MB + 1) * MIB,
        64 * MIB + 1,
        64 * MIB + 4096,
    ],
)
def test_invalid_memory_limit_bytes_rejected_before_job_or_worker(bad_bytes):
    job_factory = Mock()
    popen = Mock()
    with pytest.raises(ValueError):
        supervisor.supervise(
            ["synthetic"],
            b"synthetic",
            5,
            job_factory=job_factory,
            popen=popen,
            memory_limit_bytes=bad_bytes,
        )
    job_factory.assert_not_called()
    popen.assert_not_called()


@pytest.mark.parametrize(
    "bad_cli",
    ["", "0", "-64", "31", "16385", "0128", "128.5", "128mb", "abc", "\u0661\u0662\u0668"],
)
def test_cli_rejects_invalid_memory_limit_before_prompt_or_worker(monkeypatch, capsys, bad_cli):
    monkeypatch.setattr(supervisor, "_hidden_console_ready", lambda: True)
    prompt = Mock()
    runner = Mock()
    monkeypatch.setattr(supervisor.getpass, "getpass", prompt)
    monkeypatch.setattr(supervisor, "supervise", runner)

    rc = supervisor.main(
        [
            "--execucao-autorizada",
            "--modo",
            "shmem",
            "--limite-memoria-mb",
            bad_cli,
        ]
    )
    assert rc == 2
    prompt.assert_not_called()
    runner.assert_not_called()
    out = capsys.readouterr().out
    assert "INCONCLUSIVO" in out
    if bad_cli:
        assert bad_cli not in out


def test_cli_forwards_explicit_memory_limit_and_omits_when_unset(monkeypatch):
    monkeypatch.setattr(supervisor, "_hidden_console_ready", lambda: True)
    monkeypatch.setattr(supervisor.getpass, "getpass", lambda _prompt: "synthetic")
    calls = []

    def fake_supervise(*args, **kwargs):
        calls.append((args, kwargs))
        return {"motivo": "timeout"}

    monkeypatch.setattr(supervisor, "supervise", fake_supervise)

    assert supervisor.main(["--execucao-autorizada", "--modo", "shmem"]) == 2
    assert len(calls[-1][0]) == 3 and calls[-1][1] == {}

    assert (
        supervisor.main(
            ["--execucao-autorizada", "--modo", "shmem", "--limite-memoria-mb", "128"]
        )
        == 2
    )
    assert len(calls[-1][0]) == 3 and calls[-1][1] == {"memory_limit_bytes": 128 * MIB}


@pytest.mark.parametrize("failure_mode", ["set_fail", "query_fail", "missing_flag", "wrong_limit"])
def test_fail_closed_when_job_memory_limit_cannot_be_applied_or_confirmed(monkeypatch, failure_mode):
    """Requisito 4: qualquer falha ao configurar ou confirmar o limite recusa execucao."""
    if os.name != "nt":
        pytest.skip("Job Object exige Windows")

    closed_handles = []

    class FakeKernel32:
        def __init__(self):
            for name in (
                "CreateJobObjectW",
                "SetInformationJobObject",
                "AssignProcessToJobObject",
                "TerminateJobObject",
                "QueryInformationJobObject",
                "CloseHandle",
            ):
                setattr(self, name, Mock())
            self.CreateJobObjectW.return_value = 0x1234

            def set_info(_handle, info_class, ptr, _size):
                assert info_class == 9
                return 0 if failure_mode == "set_fail" else 1

            def query_info(_handle, info_class, ptr, _size, _ret):
                assert info_class == 9
                if failure_mode == "query_fail":
                    return 0
                struct_obj = ctypes.cast(ptr, ctypes.POINTER(supervisor.ExtendedLimit)).contents
                if failure_mode == "missing_flag":
                    struct_obj.BasicLimitInformation.LimitFlags = supervisor.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                    struct_obj.JobMemoryLimit = 128 * MIB
                elif failure_mode == "wrong_limit":
                    struct_obj.BasicLimitInformation.LimitFlags = (
                        supervisor.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                        | supervisor.JOB_OBJECT_LIMIT_JOB_MEMORY
                    )
                    struct_obj.JobMemoryLimit = 256 * MIB
                return 1

            def close_handle(handle):
                closed_handles.append(handle)
                return 1

            self.SetInformationJobObject.side_effect = set_info
            self.QueryInformationJobObject.side_effect = query_info
            self.CloseHandle.side_effect = close_handle

    monkeypatch.setattr(supervisor.ctypes, "WinDLL", lambda *_a, **_kw: FakeKernel32())
    popen = Mock()
    resume = Mock()
    exchange = Mock()

    outcome = supervisor.supervise(
        ["synthetic"],
        b"SYNTH_SECRET_NEVER_LEAK",
        10,
        popen=popen,
        resume=resume,
        exchange=exchange,
        memory_limit_bytes=128 * MIB,
    )

    assert outcome["status"] == "INCONCLUSIVO"
    assert outcome["motivo"] == "falha_supervisao"
    assert outcome["limpeza_confirmada"] is True
    assert "output" not in outcome
    assert "SYNTH_SECRET_NEVER_LEAK" not in repr(outcome)
    assert closed_handles == [0x1234]
    popen.assert_not_called()
    resume.assert_not_called()
    exchange.assert_not_called()


@pytest.mark.skipif(os.name != "nt", reason="Job Object exige Windows")
def test_real_job_applies_and_confirms_memory_limit_in_kernel():
    job_default = supervisor.Job()
    try:
        assert job_default.memory_limit() is None
    finally:
        job_default.close()

    limit = 128 * MIB
    job_limited = supervisor.Job(memory_limit_bytes=limit)
    try:
        assert job_limited.memory_limit() == limit
    finally:
        job_limited.close()


@pytest.mark.skipif(os.name != "nt", reason="Job Object exige Windows")
def test_real_job_memory_limit_blocks_excessive_allocation_and_cleans_up():
    """Comprova no kernel Windows que o teto e aplicado ao processo e a filhos no mesmo Job."""
    # Caso 1: processo tenta alocar acima do teto e captura MemoryError de forma controlada
    caught_code = (
        "try:\n"
        "    buf = bytearray(192 * 1024 * 1024)\n"
        "    print('unexpected_ok')\n"
        "except MemoryError:\n"
        "    print('memory_error_enforced')\n"
    )
    res_caught = supervisor.supervise(
        _child_cmd(caught_code),
        b"synthetic",
        15,
        memory_limit_bytes=96 * MIB,
    )
    assert res_caught["motivo"] == "concluido"
    assert res_caught["exit_code"] == 0
    assert res_caught["limpeza_confirmada"] is True
    assert res_caught["output"].strip() == b"memory_error_enforced"

    # Caso 2: alocacao nao tratada encerra o worker com falha controlada sem vazar segredos
    unhandled_code = (
        "secret = 'SYNTH_SECRET_OOM_99'\n"
        "buf = bytearray(192 * 1024 * 1024)\n"
        "print(len(buf))\n"
    )
    res_unhandled = supervisor.supervise(
        _child_cmd(unhandled_code),
        b"SYNTH_SECRET_OOM_99",
        15,
        memory_limit_bytes=96 * MIB,
    )
    assert res_unhandled["limpeza_confirmada"] is True
    assert res_unhandled["motivo"] == "concluido" and res_unhandled["exit_code"] == 1
    assert res_unhandled["output"] == b""
    assert "SYNTH_SECRET_OOM_99" not in repr(res_unhandled)

    # Caso 3: soma de memoria entre pai e filho dentro do mesmo Job Object respeita teto global
    parent_and_child = (
        "import subprocess\n"
        "hold = bytearray(48 * 1024 * 1024)\n"
        "hold[0] = 1\n"
        "child = subprocess.run(\n"
        "    [sys.executable, '-I', '-B', '-c',\n"
        "     'try:\\n b = bytearray(96*1024*1024)\\n print(\"ok\")\\nexcept MemoryError:\\n print(\"job_capped\")'],\n"
        "    capture_output=True, text=True, timeout=10\n"
        ")\n"
        "print(child.stdout.strip())\n"
    )
    res_multi = supervisor.supervise(
        _child_cmd(parent_and_child),
        b"synthetic",
        20,
        memory_limit_bytes=128 * MIB,
    )
    assert res_multi["motivo"] == "concluido"
    assert res_multi["exit_code"] == 0
    assert res_multi["limpeza_confirmada"] is True
    assert res_multi["total_processos"] >= 2
    assert res_multi["output"].strip() == b"job_capped"


@pytest.mark.skipif(os.name != "nt", reason="Cadeia A1 + Job Object exigem Windows")
def test_end_to_end_a1_memory_limit_enforced_preserves_last_valid_snapshot(
    private_destination, tls_persistent_receiver, monkeypatch, capsys, tmp_path
):
    """Requisito 3 + 4 ponta a ponta:
    1) Publica snapshot #1 com --limite-memoria-mb 256 (sucesso real).
    2) Executa extracao #2 com --limite-memoria-mb 96 e alocacao de 192 MiB durante a extracao:
       falha controlada, zero gravacao incompleta na custodia NTFS, zero envio HTTPS e
       preservacao integral do snapshot #1 no painel.
    3) Recusa execucao quando a configuracao do limite falha (SetInformationJobObject == 0),
       sem iniciar worker nem tocar custodia/transporte.
    """
    folder, sid, parent = private_destination
    db_v1 = _seed_dataset_v1(tmp_path / "source_v1.sqlite3")
    db_v2 = _seed_dataset_v2(tmp_path / "source_v2.sqlite3")
    audit_v1 = tmp_path / "audit_v1.json"
    audit_v2 = tmp_path / "audit_v2.json"

    # Wrapper sintetico temporario que reutiliza d216b_a1_worker sem alterar arquivos D2.16-B
    oom_wrapper = tmp_path / "d216d_oom_worker_wrapper.py"
    oom_wrapper.write_text(
        "\n".join(
            [
                "import importlib.util, os, sys",
                "from pathlib import Path",
                f"ROOT = Path({str(ROOT)!r})",
                "sys.path.insert(0, str(ROOT / 'src'))",
                "sys.path.insert(0, str(ROOT / 'tests'))",
                "import d216b_a1_worker as w",
                "if os.environ.get('IBD_D216D_ALLOC_MB'):",
                "    alloc_mb = int(os.environ['IBD_D216D_ALLOC_MB'])",
                "    orig_load_sup = w._load_supervisor",
                "    def wrapped_sup():",
                "        sup = orig_load_sup()",
                "        orig_load_isolated = sup._load_isolated_core",
                "        def wrapped_isolated():",
                "            mod = orig_load_isolated()",
                "            orig_extract = mod.extract_snapshot",
                "            def oom_extract(*args, **kwargs):",
                "                _boom = bytearray(alloc_mb * 1024 * 1024)",
                "                return orig_extract(*args, **kwargs)",
                "            mod.extract_snapshot = oom_extract",
                "            return mod",
                "        sup._load_isolated_core = wrapped_isolated",
                "        return sup",
                "    w._load_supervisor = wrapped_sup",
                "raise SystemExit(w.main())",
            ]
        ),
        encoding="utf-8",
    )

    real_supervise = supervisor.supervise
    observed_limits = []

    def supervised_with_real_job(command, payload, timeout, *, memory_limit_bytes=None):
        observed_limits.append(memory_limit_bytes)
        return real_supervise(
            [sys.executable, "-I", "-B", str(oom_wrapper)],
            payload,
            timeout,
            memory_limit_bytes=memory_limit_bytes,
        )

    monkeypatch.setattr(supervisor, "supervise", supervised_with_real_job)
    monkeypatch.setattr(supervisor, "_hidden_console_ready", lambda: True)
    monkeypatch.delenv("SQLCONNECT", raising=False)

    # --- Rodada 1: sucesso sob --limite-memoria-mb 256 ---
    monkeypatch.setenv("IBD_D216B_SOURCE_DB", str(db_v1))
    monkeypatch.setenv("IBD_D216B_AUDIT_FILE", str(audit_v1))
    monkeypatch.delenv("IBD_D216D_ALLOC_MB", raising=False)
    monkeypatch.setattr(supervisor.getpass, "getpass", _make_prompt(destination=folder))

    base_args = [
        "--execucao-autorizada",
        "--modo",
        "extracao-isolada",
        "--empresa",
        "1",
        "--empresa",
        "2",
        "--data-base",
        "2026-11-30",
        "--contrato",
        "json-v3",
        "--snapshot-version",
        "3",
        "--fonte-aso",
        "monitoramento_saude",
        "--enviar-https",
        "--https-url",
        tls_persistent_receiver.url,
        "--https-sender-id",
        "synthetic",
        "--https-key-id",
        "key",
        "--https-ca-file",
        str(tls_persistent_receiver.cert),
    ]

    rc1 = supervisor.main(base_args + ["--limite-memoria-mb", "256"])
    out1 = capsys.readouterr().out
    assert rc1 == 0, out1
    assert observed_limits[-1] == 256 * MIB

    with sqlite3.connect(folder / "homologacao.sqlite") as custody_db:
        snap1_rows = custody_db.execute("SELECT id FROM snapshots").fetchall()
    assert len(snap1_rows) == 1
    snap1_id = snap1_rows[0][0]

    imported = sync.import_inbox(
        tls_persistent_receiver.inbox,
        tls_persistent_receiver.panel_db,
    )
    assert imported == 1
    assert _sqlite_integrity_ok(tls_persistent_receiver.panel_db)

    # --- Rodada 2: OOM sob --limite-memoria-mb 96 (alocacao de 192 MiB durante extracao) ---
    monkeypatch.setenv("IBD_D216B_SOURCE_DB", str(db_v2))
    monkeypatch.setenv("IBD_D216B_AUDIT_FILE", str(audit_v2))
    monkeypatch.setenv("IBD_D216D_ALLOC_MB", "192")
    monkeypatch.setattr(
        supervisor.getpass,
        "getpass",
        _make_prompt(destination=folder, forbid_hmac=True),
    )

    rc2 = supervisor.main(base_args + ["--limite-memoria-mb", "96"])
    out2 = capsys.readouterr()
    assert rc2 == 2
    assert observed_limits[-1] == 96 * MIB
    assert "INCONCLUSIVO" in out2.out
    assert SYNTH_DB_SECRET not in out2.out + out2.err
    assert SYNTH_HMAC_HEX not in out2.out + out2.err

    # Confirma entrada em SNAPSHOT + rollback + close da conexao SQL sem atingir custodia privada
    audit_v2_data = json.loads(audit_v2.read_text(encoding="utf-8"))
    assert audit_v2_data["isolation_checks"] >= 1
    assert audit_v2_data["rollback_count"] >= 1
    assert audit_v2_data["closed"] is True
    assert audit_v2_data["active_connections"] == 0
    assert "before_private_write" not in [entry["event"] for entry in audit_v2_data["events"]]

    # Nenhum snapshot incompleto gravado na custodia privada NTFS
    with sqlite3.connect(folder / "homologacao.sqlite") as custody_db:
        snap_rows_after = custody_db.execute("SELECT id FROM snapshots").fetchall()
    assert snap_rows_after == [(snap1_id,)]

    # Nenhum arquivo novo na inbox e painel preserva snapshot #1 integro
    assert (
        sync.import_inbox(
            tls_persistent_receiver.inbox,
            tls_persistent_receiver.panel_db,
        )
        == 0
    )
    assert _sqlite_integrity_ok(tls_persistent_receiver.panel_db)
    source = StoredSource(tls_persistent_receiver.panel_db, allow_v3=True).for_request()
    assert source.snapshot_metadata().snapshot_id == snap1_id
    assert {row["employee"] for row in source.vacations()} == {
        "Ana Sintetica",
        "Carlos Sintetico",
        "Diana Sintetica",
    }

    # --- Rodada 3: falha na configuracao do limite no Job recusa execucao ---
    def failing_supervise(command, payload, timeout, *, memory_limit_bytes=None):
        def broken_job_factory(*, memory_limit_bytes=None):
            raise RuntimeError("SetInformationJobObject falhou")

        return real_supervise(
            [sys.executable, "-I", "-B", str(oom_wrapper)],
            payload,
            timeout,
            job_factory=broken_job_factory,
            memory_limit_bytes=memory_limit_bytes,
        )

    monkeypatch.setattr(supervisor, "supervise", failing_supervise)
    rc3 = supervisor.main(base_args + ["--limite-memoria-mb", "128"])
    out3 = capsys.readouterr()
    assert rc3 == 2
    assert "INCONCLUSIVO: falha_supervisao" in out3.out
    assert SYNTH_DB_SECRET not in out3.out + out3.err
    assert _sqlite_integrity_ok(tls_persistent_receiver.panel_db)
    assert (
        StoredSource(tls_persistent_receiver.panel_db, allow_v3=True)
        .for_request()
        .snapshot_metadata()
        .snapshot_id
        == snap1_id
    )
