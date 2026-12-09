"""Integração sintética do worker supervisionado e da custódia NTFS."""
import importlib.util
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_f2_branch_projection import snapshot
from test_ntfs_homologation_directory import module as provision
from test_ntfs_private_snapshot import module as private
from test_verify_sqlanywhere17_metadata import Connection
from test_verify_sqlanywhere17_metadata import module as verifier

ROOT = Path(__file__).resolve().parents[1]
SUPERVISOR_PATH = ROOT / "scripts" / "supervise_sqlanywhere17_metadata.py"
spec = importlib.util.spec_from_file_location("isolated_supervisor", SUPERVISOR_PATH)
supervisor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(supervisor)
storage = supervisor._load_private_sqlite()

CORE_PATH = ROOT / "scripts" / "extract_sqlanywhere17_isolated.py"
core_spec = importlib.util.spec_from_file_location("h044_isolated_core", CORE_PATH)
core = importlib.util.module_from_spec(core_spec)
core_spec.loader.exec_module(core)
SUPERVISED_FIXTURE = Path(__file__).with_name("h044_supervisor_worker.py")


@pytest.fixture
def private_destination(tmp_path):
    if os.name != "nt":
        pytest.skip("Destino privado NTFS requer Windows (whoami.exe e DACLs NTFS)")
    who = subprocess.run(["whoami.exe", "/user", "/fo", "csv", "/nh"],
                         capture_output=True, text=True, check=True)
    sid = re.search(r"S-1-5-21-(?:[0-9]+-){3}[0-9]+", who.stdout).group()
    target = tmp_path / "IBD-HOMOLOGACAO-H044"
    provision.create_empty_directory(target, sid)
    return target, sid, tmp_path


def _worker_input(destination, *, companies="[1,2]", intervalo_passadas="0"):
    return {
        "mode": "extracao-isolada",
        "server": "engine",
        "database": "banco",
        "file_identity": r"C:\dados\base.db",
        "uid": "EXTERNO",
        "pwd": "fixture_secret",
        "empresas": companies,
        "destino": str(destination),
        "contrato": "json-v1",
        "data_base": "2026-11-30",
        "intervalo_passadas": intervalo_passadas,
    }


@pytest.mark.parametrize('value', [None, '', '20261130', '2026-2-03', '2026-02-30', '2026-11-30T00:00:00'])
def test_isolated_cli_rejects_bad_date_before_prompt_or_worker(monkeypatch, capsys, value):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    prompt, runner = Mock(), Mock()
    monkeypatch.setattr(supervisor.getpass, 'getpass', prompt)
    monkeypatch.setattr(supervisor, 'supervise', runner)
    args = ['--execucao-autorizada', '--modo', 'extracao-isolada', '--empresa', '1', '--contrato', 'json-v1']
    if value is not None:
        args += ['--data-base', value]
    assert supervisor.main(args) == 2
    prompt.assert_not_called()
    runner.assert_not_called()
    output = capsys.readouterr().out
    assert not value or value not in output


@pytest.mark.parametrize('value', [None, '', '20261130', '2026-02-30', '2026-11-30T00:00:00'])
def test_isolated_worker_rejects_bad_date_before_connection(monkeypatch, capsys, value):
    payload = _worker_input('synthetic')
    if value is None:
        del payload['data_base']
    else:
        payload['data_base'] = value
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    connect = Mock()
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=connect))
    assert supervisor._worker() == 2
    assert json.loads(capsys.readouterr().out)['status'] == 'INCONCLUSIVO'
    connect.assert_not_called()


def test_isolated_worker_passes_date_object_to_core_without_database(monkeypatch, capsys):
    payload = _worker_input('synthetic')
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    extract = Mock(return_value=snapshot())
    fake_core = SimpleNamespace(executable_extraction_scope=lambda rows: tuple(rows),
                                extract_after_guard=extract, encode_snapshot=lambda value: b'synthetic')
    fake_private = SimpleNamespace(_api=lambda: (), _current_sid=lambda: 'synthetic',
                                   validate_private_directory=lambda *_a, **_k: None)
    fake_storage = SimpleNamespace(write_private_snapshot=lambda *_a, **_k: 'synthetic',
                                   read_private_snapshot=lambda *_a, **_k: snapshot())
    monkeypatch.setattr(supervisor, '_load_isolated_core', lambda: fake_core)
    monkeypatch.setattr(supervisor, '_load_private_snapshot', lambda: fake_private)
    monkeypatch.setattr(supervisor, '_load_private_sqlite', lambda: fake_storage)
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: object())
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=Mock()))
    assert supervisor._worker() == 0
    assert extract.call_args.kwargs['reference_date'] == date(2026, 11, 30)
    assert json.loads(capsys.readouterr().out)['codigo'] == 'snapshot_v1_gravado'


def _prepare_worker(monkeypatch, connections, *, destination, companies="[1,2]", core_module=core,
                    writer=None):
    monkeypatch.delenv("SQLCONNECT", raising=False)
    monkeypatch.delenv("IBD_EXTRACTION_SCOPE_MODE", raising=False)
    monkeypatch.delenv("IBD_EXTRACTION_COMPANIES", raising=False)
    monkeypatch.setattr(supervisor.sys, "stdin", SimpleNamespace(
        buffer=io.BytesIO(json.dumps(_worker_input(destination, companies=companies)).encode("utf-8"))))
    monkeypatch.setattr(supervisor, "_load_verifier", lambda: verifier)
    monkeypatch.setattr(supervisor, "_load_isolated_core", lambda: core_module)
    monkeypatch.setattr(supervisor, "_load_private_snapshot", lambda: private)
    if writer is not None:
        monkeypatch.setattr(storage, "write_private_snapshot", writer)
    monkeypatch.setattr(supervisor, "_load_private_sqlite", lambda: storage)
    monkeypatch.setattr(core_module, "extract_snapshot", Mock(return_value=snapshot()))
    conn_list = connections if isinstance(connections, list) else [connections]
    connect = Mock(side_effect=conn_list)
    monkeypatch.setitem(sys.modules, "pyodbc", SimpleNamespace(connect=connect))
    return connect


@pytest.mark.skipif(os.name != "nt", reason="Custódia NTFS e Job Object exigem Windows")
def test_worker_uses_real_shmem_guards_and_real_private_write(private_destination, monkeypatch, capsys):
    folder, _sid, parent = private_destination
    conns = []
    for _ in range(2):
        conn = Connection()
        conn.identity = ("engine", "banco", r"C:\dados\base.db", "EXTERNO", "SharedMemory")
        conns.append(conn)
    real_write = storage.write_private_snapshot
    def store_after_close(destination, payload, **kwargs):
        assert all(c.rolled_back and c.closed for c in conns)
        return real_write(destination, payload, **kwargs)
    connect = _prepare_worker(monkeypatch, conns, destination=folder, writer=store_after_close)
    publish = Mock(side_effect=AssertionError("publicação proibida"))
    from integracao_bd_dominio import sync
    monkeypatch.setattr(sync, "_publish_and_send", publish)

    assert supervisor._worker() == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"status": "CONCLUIDO", "codigo": "snapshot_v1_gravado"}
    assert captured.err == "" and "fixture_secret" not in captured.out + captured.err
    assert connect.call_count == 2
    assert all(c.rolled_back and c.closed for c in conns)
    assert core.extract_snapshot.call_args.kwargs["reference_date"] == date(2026, 11, 30)
    assert all(cursor.closed for c in conns for cursor in c.cursors)
    assert connect.call_args.kwargs == {"UID": "EXTERNO", "PWD": "fixture_secret", "timeout": 15}
    assert "LINKS=ShMem" in connect.call_args.args[0] and "TCPIP" not in connect.call_args.args[0]
    assert publish.call_count == 0
    assert storage.read_private_snapshot(folder, snapshot()["snapshot_id"], operator_sid=_sid, operational_dirs=[parent / "operacional"]) == snapshot()
    with sqlite3.connect(folder / 'homologacao.sqlite') as db:
        assert db.execute('SELECT COUNT(*) FROM snapshots').fetchone()[0] == 1
    assert parent.exists()


@pytest.mark.skipif(os.name != "nt", reason="Custódia NTFS exige Windows")
@pytest.mark.parametrize("failure,expected", [
    ("server", "servidor_banco_divergente"),
    ("protocol", "protocolo_inconclusivo"),
    ("autocommit", "autocommit_indeterminado"),
    ("rollback", "limpeza_falhou"),
    ("close", "limpeza_falhou"),
])
def test_worker_failures_never_publish_and_preserve_previous(private_destination, monkeypatch, capsys, failure, expected):
    folder, _sid, _parent = private_destination
    old = folder / "previous.snapshot.json"
    old.write_bytes(b"synthetic previous")
    connection = Connection()
    connection.identity = ("wrong" if failure == "server" else "engine", "banco",
                           r"C:\dados\base.db", "EXTERNO", "SharedMemory")
    if failure == "protocol":
        connection.identity = ("engine", "banco", r"C:\dados\base.db", "EXTERNO", "TCPIP")
    if failure == "autocommit":
        connection.autocommit = "invalid"
    if failure == "rollback":
        connection.rollback = Mock(side_effect=RuntimeError("fixture_secret"))
    if failure == "close":
        connection.close = Mock(side_effect=RuntimeError("fixture_secret"))
    connect = _prepare_worker(monkeypatch, [connection], destination=folder)

    assert supervisor._worker() == 2
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["status"] == "INCONCLUSIVO" and report["motivo"] == expected
    assert "fixture_secret" not in captured.out + captured.err
    assert old.read_bytes() == b"synthetic previous"
    assert not (folder / (snapshot()["snapshot_id"] + ".snapshot.json")).exists()
    if failure in ("server", "protocol"):
        connect.assert_called_once()
        assert connection.rolled_back and connection.closed


@pytest.mark.skipif(os.name != "nt", reason="Custódia NTFS exige Windows")
def test_worker_rejects_bad_scope_and_directory_before_connect(tmp_path, monkeypatch, capsys):
    bad_directory = tmp_path / "IBD-HOMOLOGACAO-nao-provisionado"
    bad_directory.mkdir()
    connection = Connection()
    connect = _prepare_worker(monkeypatch, connection, destination=bad_directory)
    assert supervisor._worker() == 2
    assert json.loads(capsys.readouterr().out)["status"] == "INCONCLUSIVO"
    connect.assert_not_called()
    assert list(bad_directory.iterdir()) == []

    provisioned, sid = tmp_path / "IBD-HOMOLOGACAO-escopo", private._current_sid(*private._api())
    provision.create_empty_directory(provisioned, sid)
    connection = Connection()
    connect = _prepare_worker(monkeypatch, connection, destination=provisioned, companies="[1,1]")
    assert supervisor._worker() == 2
    assert json.loads(capsys.readouterr().out)["status"] == "INCONCLUSIVO"
    connect.assert_not_called()
    assert list(provisioned.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Custódia NTFS exige Windows")
def test_worker_refuses_existing_final_without_replacing_it(private_destination, monkeypatch, capsys):
    folder, _sid, _parent = private_destination
    final = folder / "previous.snapshot.json"
    final.write_bytes(b"synthetic previous final")
    storage.write_private_snapshot(folder, json.dumps(snapshot()).encode(), operator_sid=_sid, operational_dirs=[_parent / "operacional"])
    conns = []
    for _ in range(2):
        conn = Connection()
        conn.identity = ("engine", "banco", r"C:\dados\base.db", "EXTERNO", "SharedMemory")
        conns.append(conn)
    connect = _prepare_worker(monkeypatch, conns, destination=folder)

    assert supervisor._worker() == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"status": "INCONCLUSIVO", "motivo": "gravacao_privada_falhou"}
    assert "fixture_secret" not in captured.out + captured.err
    assert final.read_bytes() == b"synthetic previous final"
    assert storage.read_private_snapshot(folder, snapshot()["snapshot_id"], operator_sid=_sid, operational_dirs=[_parent / "operacional"]) == snapshot()
    assert connect.call_count == 2


@pytest.mark.skipif(os.name != "nt", reason="Entrada supervisionada exige Windows")
def test_cli_requires_v1_explicit_companies_and_reports_only_fixed_status(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(supervisor, "_hidden_console_ready", lambda: True)
    entered = iter(("engine", "banco", r"C:\dados\base.db", "EXTERNO", "fixture_secret", str(tmp_path / "IBD-HOMOLOGACAO-x")))
    monkeypatch.setattr(supervisor.getpass, "getpass", lambda _prompt: next(entered))
    sent = []
    monkeypatch.setattr(supervisor, "supervise", lambda _cmd, payload, _timeout: (
        sent.append(json.loads(payload)) or {"motivo": "concluido", "exit_code": 0,
                                               "output": b'{"status":"CONCLUIDO","codigo":"snapshot_v1_gravado"}',
                                               "limpeza_confirmada": True}))
    args = ["--execucao-autorizada", "--modo", "extracao-isolada", "--empresa", "1",
            "--empresa", "2", "--contrato", "json-v1", "--data-base", "2026-11-30"]
    assert supervisor.main(args) == 0
    out = capsys.readouterr()
    assert out.out.strip() == "CONCLUIDO: snapshot_v1_gravado" and out.err == ""
    assert sent[0]["mode"] == "extracao-isolada" and sent[0]["contrato"] == "json-v1"
    assert json.loads(sent[0]["empresas"]) == [1, 2]
    assert sent[0]["data_base"] == "2026-11-30"
    assert "fixture_secret" in sent[0]["pwd"] and "fixture_secret" not in out.out + out.err

    monkeypatch.setattr(supervisor, "supervise", Mock())
    assert supervisor.main(args[:3] + ["--empresa", "0", "--contrato", "json-v1"]) == 2
    supervisor.supervise.assert_not_called()
    assert supervisor.main(args[:3] + ["--empresa", "1", "--contrato", "json-v2"]) == 2
    supervisor.supervise.assert_not_called()


@pytest.mark.skipif(os.name != "nt", reason="Job Object exige Windows")
def test_supervisor_timeout_before_promotion_preserves_previous(private_destination):
    folder, _sid, _parent = private_destination
    previous = folder / "previous.snapshot.json"
    previous.write_bytes(b"synthetic previous")
    final = folder / (snapshot()["snapshot_id"] + ".snapshot.json")
    code = ("import time; time.sleep(30); "
            f"open({str(final)!r}, 'wb').write(b'partial')")
    outcome = supervisor.supervise([sys.executable, "-I", "-c", code], b"synthetic", 1)
    assert outcome["motivo"] == "timeout" and outcome["limpeza_confirmada"]
    assert previous.read_bytes() == b"synthetic previous" and not final.exists()


@pytest.mark.skipif(os.name != "nt", reason="Job Object exige Windows")
def test_real_job_supervises_synthetic_worker_through_private_write(private_destination, monkeypatch):
    folder, _sid, _parent = private_destination
    monkeypatch.delenv("SQLCONNECT", raising=False)
    monkeypatch.delenv("IBD_EXTRACTION_SCOPE_MODE", raising=False)
    payload = json.dumps(_worker_input(folder), ensure_ascii=True).encode("ascii")
    outcome = supervisor.supervise([sys.executable, "-I", str(SUPERVISED_FIXTURE)], payload, 15)
    assert outcome["motivo"] == "concluido" and outcome["exit_code"] == 0, outcome.get("output", b"")
    assert outcome["limpeza_confirmada"] is True
    assert json.loads(outcome["output"]) == {"status": "CONCLUIDO", "codigo": "snapshot_v1_gravado"}
    assert storage.read_private_snapshot(folder, snapshot()["snapshot_id"], operator_sid=_sid, operational_dirs=[_parent / "operacional"]) == snapshot()
