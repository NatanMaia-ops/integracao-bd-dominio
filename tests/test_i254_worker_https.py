import importlib.util
import json
import io
import os
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_f2_branch_projection import snapshot
from test_h044_supervised_isolated import _prepare_worker, _worker_input, core, private_destination, storage, supervisor
from test_verify_sqlanywhere17_metadata import Connection
from test_snapshot_v3_contract import v3

spec = importlib.util.spec_from_file_location('private_https', Path(__file__).resolve().parents[1] / 'scripts' / 'send_private_https.py')
sender = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sender)


def options(folder, sid, parent):
    return dict(directory=folder, identifier=snapshot()['snapshot_id'], operator_sid=sid,
                operational_dirs=[parent / 'operacional'], url='https://example.test/ingest',
                sender_id='synthetic', key_id='key', secret=b'x' * 32, companies=(1, 2))


def test_worker_to_https_without_odbc_and_handles_released(private_destination, monkeypatch, capsys):
    folder, sid, parent = private_destination
    connection = Connection()
    connection.identity = ('engine', 'banco', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    _prepare_worker(monkeypatch, connection, destination=folder)
    assert supervisor._worker() == 0
    assert connection.rolled_back and connection.closed
    capsys.readouterr()
    monkeypatch.setitem(sys.modules, 'pyodbc', None)
    monkeypatch.setattr(sender, '_load_private', lambda: storage)
    def send(payload, **kwargs):
        path = folder / 'homologacao.sqlite'
        os.rename(path, folder / 'released.sqlite')
        os.rename(folder / 'released.sqlite', path)
        assert json.loads(payload.snapshot) == snapshot()
        from integracao_bd_dominio.sftp_payload import validate_payload
        assert validate_payload(payload.snapshot, payload.manifest, payload.snapshot_id) == payload
        return 'published'
    monkeypatch.setattr(sender.https_client, 'send', send)
    assert sender.send_private(**options(folder, sid, parent)) == 'published'


def test_concurrent_worker_write_rejected_during_capture(private_destination, monkeypatch):
    folder, sid, parent = private_destination
    args = options(folder, sid, parent)
    raw = json.dumps(snapshot()).encode()
    storage.write_private_snapshot(folder, raw, operator_sid=sid, operational_dirs=args['operational_dirs'])
    original = storage._load
    attempted = []
    def load(name):
        module = original(name)
        if name == 'isolated_sqlite_transactions':
            read = module.read_snapshot
            def guarded(*a, **kw):
                with pytest.raises((RuntimeError, ValueError)):
                    storage.write_private_snapshot(folder, raw, operator_sid=sid, operational_dirs=args['operational_dirs'])
                attempted.append(True)
                return read(*a, **kw)
            module.read_snapshot = guarded
        return module
    monkeypatch.setattr(storage, '_load', load)
    assert storage.capture_private_payload(folder, args['identifier'], operator_sid=sid, operational_dirs=args['operational_dirs'])
    assert attempted == [True]


def test_wal_sidecar_is_rejected_without_transport(private_destination, monkeypatch):
    folder, sid, parent = private_destination
    args = options(folder, sid, parent)
    storage.write_private_snapshot(folder, json.dumps(snapshot()).encode(), operator_sid=sid, operational_dirs=args['operational_dirs'])
    (folder / 'homologacao.sqlite-wal').write_bytes(b'synthetic')
    monkeypatch.setattr(sender, '_load_private', lambda: storage)
    monkeypatch.setattr(sender.https_client, 'send', lambda *a, **kw: pytest.fail('envio proibido'))
    with pytest.raises(ValueError): sender.send_private(**args)


def test_worker_failure_no_snapshot_means_no_transmission(private_destination, monkeypatch, capsys):
    folder, sid, parent = private_destination
    connection = Connection()
    connection.identity = ('wrong', 'banco', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    _prepare_worker(monkeypatch, connection, destination=folder)
    assert supervisor._worker() == 2
    capsys.readouterr()
    monkeypatch.setattr(sender, '_load_private', lambda: storage)
    monkeypatch.setattr(sender.https_client, 'send', lambda *a, **kw: pytest.fail('envio proibido'))
    with pytest.raises(ValueError): sender.send_private(**options(folder, sid, parent))


def test_v3_requires_explicit_version_source_and_scope(private_destination, monkeypatch):
    folder, sid, parent = private_destination
    value = v3.__wrapped__()
    args = options(folder, sid, parent)
    storage.write_private_snapshot(folder, json.dumps(value).encode(), operator_sid=sid, operational_dirs=args['operational_dirs'], allow_v3=True)
    monkeypatch.setattr(sender, '_load_private', lambda: storage)
    monkeypatch.setattr(sender.https_client, 'send', lambda *a, **kw: 'published')
    with pytest.raises(ValueError): sender.send_private(**args)
    assert sender.send_private(**args, snapshot_version=3, fonte_aso='monitoramento_saude') == 'published'
    with pytest.raises(ValueError): sender.send_private(**args, snapshot_version=3, fonte_aso='atestados_ocupacionais')


def test_worker_v3_to_sender_with_explicit_source(private_destination, monkeypatch, capsys):
    folder, sid, parent = private_destination
    connection = Connection()
    connection.identity = ('engine', 'banco', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    _prepare_worker(monkeypatch, connection, destination=folder)
    data = v3.__wrapped__()
    monkeypatch.setattr(core, 'extract_snapshot', Mock(return_value=data))
    request = _worker_input(folder)
    request.update(contrato='json-v3', snapshot_version='3', fonte_aso='monitoramento_saude')
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(request).encode())))
    assert supervisor._worker() == 0
    assert connection.closed and connection.rolled_back
    capsys.readouterr()
    monkeypatch.setitem(sys.modules, 'pyodbc', None)
    monkeypatch.setattr(sender, '_load_private', lambda: storage)
    def send(payload, **kwargs):
        assert json.loads(payload.snapshot) == data
        assert kwargs['allow_v3'] is True
        return 'published'
    monkeypatch.setattr(sender.https_client, 'send', send)
    assert sender.send_private(**options(folder, sid, parent), snapshot_version=3, fonte_aso='monitoramento_saude') == 'published'


def test_private_storage_uses_persist_journal(private_destination):
    folder, sid, parent = private_destination
    args = options(folder, sid, parent)
    storage.write_private_snapshot(folder, json.dumps(snapshot()).encode(), operator_sid=sid, operational_dirs=args['operational_dirs'])
    with storage._open(folder, operator_sid=sid, operational_dirs=args['operational_dirs'], create=False) as (connection, _):
        assert connection.execute('PRAGMA journal_mode').fetchone()[0].lower() == 'persist'


def test_sqlite_wal_header_rejected(private_destination, monkeypatch):
    folder, sid, parent = private_destination
    args = options(folder, sid, parent)
    storage.write_private_snapshot(folder, json.dumps(snapshot()).encode(), operator_sid=sid, operational_dirs=args['operational_dirs'])
    with sqlite3.connect(folder / 'homologacao.sqlite') as db:
        assert db.execute('PRAGMA journal_mode=WAL').fetchone()[0].lower() == 'wal'
    monkeypatch.setattr(sender, '_load_private', lambda: storage)
    monkeypatch.setattr(sender.https_client, 'send', lambda *a, **kw: pytest.fail('envio proibido'))
    with pytest.raises(ValueError): sender.send_private(**args)


def test_worker_returns_identifier_from_confirmed_v3(private_destination, monkeypatch, capsys):
    folder, sid, parent = private_destination
    connection = Connection()
    connection.identity = ('engine', 'banco', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    _prepare_worker(monkeypatch, connection, destination=folder)
    data = v3.__wrapped__()
    monkeypatch.setattr(core, 'extract_snapshot', Mock(return_value=data))
    request = _worker_input(folder)
    request.update(contrato='json-v3', snapshot_version='3', fonte_aso='monitoramento_saude', retorno_identificador='yes')
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(request).encode())))
    assert supervisor._worker() == 0
    assert json.loads(capsys.readouterr().out) == {'status': 'CONCLUIDO', 'codigo': 'snapshot_v3_gravado', 'snapshot_id': data['snapshot_id']}
    assert connection.closed and connection.rolled_back


def test_supervisor_never_calls_sender_after_failed_worker(monkeypatch, capsys):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda prompt: 'synthetic')
    monkeypatch.setattr(supervisor, 'supervise', lambda *args: {'motivo': 'timeout'})
    monkeypatch.setattr(supervisor, '_load_https_sender', lambda: pytest.fail('envio proibido'))
    result = supervisor.main(['--execucao-autorizada', '--modo', 'extracao-isolada', '--empresa', '1',
        '--data-base', '2026-11-30', '--contrato', 'json-v3', '--snapshot-version', '3',
        '--fonte-aso', 'monitoramento_saude', '--enviar-https', '--https-url', 'https://localhost/ingest',
        '--https-sender-id', 'synthetic', '--https-key-id', 'key'])
    assert result == 2
    assert 'timeout' in capsys.readouterr().out


def test_supervisor_passes_only_current_worker_identifier(monkeypatch, capsys):
    identifier = snapshot()['snapshot_id']
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda prompt: 'ab' * 32 if 'HMAC' in prompt else 'synthetic')
    report = {'status': 'CONCLUIDO', 'codigo': 'snapshot_v3_gravado', 'snapshot_id': identifier}
    def supervise(command, payload, timeout):
        assert json.loads(payload)['retorno_identificador'] == 'yes'
        return {'motivo': 'concluido', 'exit_code': 0, 'output': json.dumps(report).encode()}
    monkeypatch.setattr(supervisor, 'supervise', supervise)
    send = Mock(return_value='published')
    monkeypatch.setattr(supervisor, '_load_https_sender', lambda: SimpleNamespace(send_private=send))
    monkeypatch.setattr(supervisor, '_load_private_snapshot', lambda: SimpleNamespace(_api=lambda: (), _current_sid=lambda: 'synthetic'))
    monkeypatch.setattr(supervisor, '_operational_directories', lambda: ['synthetic'])
    result = supervisor.main(['--execucao-autorizada', '--modo', 'extracao-isolada', '--empresa', '1',
        '--data-base', '2026-11-30', '--contrato', 'json-v3', '--snapshot-version', '3',
        '--fonte-aso', 'monitoramento_saude', '--enviar-https', '--https-url', 'https://localhost/ingest',
        '--https-sender-id', 'synthetic', '--https-key-id', 'key'])
    assert result == 0
    assert send.call_args.args[1] == identifier
    assert 'importação não confirmada' in capsys.readouterr().out
