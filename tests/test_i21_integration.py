"""Integração offline do contrato v3 supervisionado."""
from datetime import date
import contextlib
import io
import json
import sqlite3
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from test_extraction_scope import db
from test_h044_supervised_isolated import core, supervisor, private_destination
from test_i18r3_producer import _source_b_schema
from integracao_bd_dominio.consistent import ConnectionObservation
from integracao_bd_dominio.snapshots import validate_snapshot


def test_core_v3_extracts_explicit_source_and_date(db, monkeypatch):
    _source_b_schema(db)
    db.execute("INSERT INTO bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR VALUES (1,10,1,'2026-01-01',1,NULL)")
    monkeypatch.setattr(
        core, 'observe_connection_state',
        lambda _conn: ConnectionObservation(autocommit=False, isolation_level='read committed'),
    )

    class Verifier:
        def run_shmem(self, connect, **kwargs):
            return kwargs['_collector'](db)

    result = core.extract_after_guard(
        Verifier(), None, companies=(1,), server='s', database='d', file_identity='f',
        uid='u', pwd='p', reference_date=date(2026, 11, 30),
        snapshot_version=3, fonte_aso='monitoramento_saude', pass_interval_seconds=0)
    assert result['version'] == 3
    assert result['fonte_aso'] == 'monitoramento_saude'
    assert result['certificates'][0]['id_aso_origem'] == 1
    validate_snapshot(result, allow_v3=True)
    with pytest.raises(ValueError):
        core.encode_snapshot(result)
    assert core.encode_snapshot(result, snapshot_version=3)


def test_supervised_worker_v3_roundtrip_in_synthetic_sqlite(db, monkeypatch, capsys):
    _source_b_schema(db)
    db.execute("INSERT INTO bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR VALUES (1,10,1,'2026-01-01',1,NULL)")
    monkeypatch.setattr(
        core, 'observe_connection_state',
        lambda _conn: ConnectionObservation(autocommit=False, isolation_level='read committed'),
    )
    class Verifier:
        def run_shmem(self, connect, **kwargs):
            return kwargs['_collector'](db)
    tx = supervisor._load_private_sqlite()._load('isolated_sqlite_transactions')
    store = sqlite3.connect(':memory:')
    store.execute('CREATE TABLE snapshots (id TEXT PRIMARY KEY, size INTEGER NOT NULL, sha256 TEXT NOT NULL, payload BLOB NOT NULL)')
    storage = SimpleNamespace(
        write_private_snapshot=lambda dest, payload, **kw: tx.insert_snapshot(store, payload, allow_v3=kw.get('allow_v3', False)),
        read_private_snapshot=lambda dest, identifier, **kw: tx.read_snapshot(store, identifier, allow_v3=kw.get('allow_v3', False)))
    private = SimpleNamespace(_api=lambda: (), _current_sid=lambda: 'synthetic', validate_private_directory=lambda *a, **k: None)
    monkeypatch.setattr(supervisor, '_load_isolated_core', lambda: core)
    monkeypatch.setattr(supervisor, '_load_private_snapshot', lambda: private)
    monkeypatch.setattr(supervisor, '_load_private_sqlite', lambda: storage)
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: Verifier())
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda prompt: 'synthetic')
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=Mock()))
    def run_worker(command, payload, timeout):
        monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(payload)))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = supervisor._worker()
        return {'motivo': 'concluido', 'exit_code': code, 'output': output.getvalue().encode()}
    monkeypatch.setattr(supervisor, 'supervise', run_worker)
    assert supervisor.main(['--execucao-autorizada', '--modo', 'extracao-isolada', '--empresa', '1',
        '--data-base', '2026-11-30', '--contrato', 'json-v3', '--snapshot-version', '3',
        '--fonte-aso', 'monitoramento_saude', '--intervalo-passadas', '0']) == 0
    assert 'snapshot_v3_gravado' in capsys.readouterr().out
    identifier = store.execute('SELECT id FROM snapshots').fetchone()[0]
    result = tx.read_snapshot(store, identifier, allow_v3=True)
    assert result['fonte_aso'] == 'monitoramento_saude'
    assert {(x['codi_emp'], x['id_aso_origem']) for x in result['certificates']} == {(1, 1)}
    with pytest.raises(ValueError):
        tx.read_snapshot(store, identifier)


def test_core_rejects_mismatched_version_before_encoding(monkeypatch):
    from test_f2_branch_projection import snapshot
    class Verifier:
        def run_shmem(self, connect, **kwargs):
            return snapshot()
    with pytest.raises(Exception):
        core.extract_after_guard(Verifier(), None, companies=(1, 2), server='s', database='d',
            file_identity='f', uid='u', pwd='p', reference_date=date(2026, 11, 30),
            snapshot_version=3, fonte_aso='monitoramento_saude', pass_interval_seconds=0)


def test_worker_rejects_unauthorized_destination_before_connection(monkeypatch, capsys):
    payload = {'mode': 'extracao-isolada', 'server': 's', 'database': 'd', 'file_identity': 'f',
        'uid': 'u', 'pwd': 'p', 'empresas': '[1]', 'destino': 'invalid', 'contrato': 'json-v3',
        'data_base': '2026-11-30', 'snapshot_version': '3', 'fonte_aso': 'monitoramento_saude'}
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    def reject(*args, **kwargs):
        raise ValueError('invalid destination')
    private = SimpleNamespace(_api=lambda: (), _current_sid=lambda: 'synthetic', validate_private_directory=reject)
    monkeypatch.setattr(supervisor, '_load_private_snapshot', lambda: private)
    connect = Mock()
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=connect))
    assert supervisor._worker() == 2
    assert json.loads(capsys.readouterr().out)['status'] == 'INCONCLUSIVO'
    connect.assert_not_called()


def test_worker_v3_real_private_storage_synthetic(db, private_destination, monkeypatch, capsys):
    folder, sid, parent = private_destination
    _source_b_schema(db)
    db.execute("INSERT INTO bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR VALUES (1,10,1,'2026-01-01',1,NULL)")
    monkeypatch.setattr(
        core, 'observe_connection_state',
        lambda _conn: ConnectionObservation(autocommit=False, isolation_level='read committed'),
    )
    class Verifier:
        def run_shmem(self, connect, **kwargs):
            return kwargs['_collector'](db)
    payload = {'mode': 'extracao-isolada', 'server': 's', 'database': 'd', 'file_identity': 'f',
        'uid': 'u', 'pwd': 'p', 'empresas': '[1]', 'destino': str(folder), 'contrato': 'json-v3',
        'data_base': '2026-11-30', 'snapshot_version': '3', 'fonte_aso': 'monitoramento_saude',
        'intervalo_passadas': '0'}
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    monkeypatch.setattr(supervisor, '_load_isolated_core', lambda: core)
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: Verifier())
    monkeypatch.setattr(supervisor, '_operational_directories', lambda: [parent / 'operacional'])
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=Mock()))
    assert supervisor._worker() == 0
    assert json.loads(capsys.readouterr().out)['codigo'] == 'snapshot_v3_gravado'
    storage = supervisor._load_private_sqlite()
    with sqlite3.connect(folder / 'homologacao.sqlite') as connection:
        identifier = connection.execute('SELECT id FROM snapshots').fetchone()[0]
    result = storage.read_private_snapshot(folder, identifier, operator_sid=sid,
        operational_dirs=[parent / 'operacional'], allow_v3=True)
    assert result['fonte_aso'] == 'monitoramento_saude'
