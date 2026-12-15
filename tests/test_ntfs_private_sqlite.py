import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from test_f2_branch_projection import snapshot
from test_ntfs_private_snapshot import private_dir
from test_h044_supervised_isolated import _prepare_worker, supervisor
from test_verify_sqlanywhere17_metadata import Connection

spec = importlib.util.spec_from_file_location('private_sqlite', Path(__file__).resolve().parents[1] / 'scripts' / 'ntfs_private_sqlite.py')
store = importlib.util.module_from_spec(spec)
spec.loader.exec_module(store)


def test_real_write_read_reopen_and_duplicate(private_dir, tmp_path):
    folder, sid = private_dir
    options = {'operator_sid': sid, 'operational_dirs': [tmp_path / 'operacional']}
    raw = json.dumps(snapshot()).encode()
    identifier = store.write_private_snapshot(folder, raw, **options)
    assert store.read_private_snapshot(folder, identifier, **options) == snapshot()
    with pytest.raises(Exception):
        store.write_private_snapshot(folder, raw, **options)
    assert store.read_private_snapshot(folder, identifier, **options) == snapshot()


def test_reject_incompatible_database(private_dir, tmp_path):
    folder, sid = private_dir
    (folder / 'homologacao.sqlite').write_bytes(b'synthetic incompatible')
    with pytest.raises(Exception):
        store.write_private_snapshot(folder, json.dumps(snapshot()).encode(), operator_sid=sid,
                                     operational_dirs=[tmp_path / 'operacional'])


@pytest.mark.parametrize('name', ['homologacao.sqlite', 'homologacao.sqlite-journal'])
def test_reject_hardlinked_database_or_journal(private_dir, tmp_path, name):
    folder, sid = private_dir
    source = tmp_path / 'synthetic-source'
    source.write_bytes(b'synthetic')
    os.link(source, folder / name)
    with pytest.raises(ValueError):
        store.write_private_snapshot(folder, json.dumps(snapshot()).encode(), operator_sid=sid,
                                     operational_dirs=[tmp_path / 'operacional'])
    assert source.read_bytes() == b'synthetic'


@pytest.mark.parametrize('name', ['homologacao.sqlite', 'homologacao.sqlite-journal'])
def test_reject_file_symlink_before_connect(private_dir, tmp_path, monkeypatch, name):
    folder, sid = private_dir
    external = tmp_path / 'external-synthetic'
    external.write_bytes(b'external synthetic')
    link = folder / name
    try:
        link.symlink_to(external)
    except OSError as error:
        pytest.skip(f'Windows recusou symlink de arquivo (winerror={getattr(error, "winerror", None)})')
    def forbidden(*args, **kwargs):
        pytest.fail('SQLite não deveria ser aberto')
    monkeypatch.setattr(store.sqlite3, 'connect', forbidden)
    with pytest.raises(ValueError):
        store.write_private_snapshot(folder, json.dumps(snapshot()).encode(), operator_sid=sid,
                                     operational_dirs=[tmp_path / 'operacional'])
    assert external.read_bytes() == b'external synthetic'


@pytest.mark.parametrize('name', ['homologacao.sqlite', 'homologacao.sqlite-journal'])
def test_reject_directory_junction_before_connect(private_dir, tmp_path, monkeypatch, name):
    folder, sid = private_dir
    external = tmp_path / 'external-dir'
    external.mkdir()
    marker = external / 'synthetic'
    marker.write_bytes(b'untouched')
    link = folder / name
    command = "New-Item -ItemType Junction -Path '" + str(link).replace("'", "''") + "' -Target '" + str(external).replace("'", "''") + "' -ErrorAction Stop | Out-Null"
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command], capture_output=True)
    if result.returncode != 0:
        pytest.skip('Windows recusou junction sintética')
    try:
        assert link.is_junction()
        monkeypatch.setattr(store.sqlite3, 'connect', lambda *args, **kwargs: pytest.fail('SQLite não deveria ser aberto'))
        with pytest.raises(ValueError):
            store.write_private_snapshot(folder, json.dumps(snapshot()).encode(), operator_sid=sid,
                                         operational_dirs=[tmp_path / 'operacional'])
        assert marker.read_bytes() == b'untouched'
    finally:
        link.rmdir()


def test_existing_journal_identity_stable(private_dir, tmp_path):
    folder, sid = private_dir
    options = {'operator_sid': sid, 'operational_dirs': [tmp_path / 'operacional']}
    data = snapshot()
    store.write_private_snapshot(folder, json.dumps(data).encode(), **options)
    journal = folder / 'homologacao.sqlite-journal'
    before = journal.stat()
    assert store.read_private_snapshot(folder, data['snapshot_id'], **options) == data
    after = journal.stat()
    assert (before.st_dev, before.st_ino) == (after.st_dev, after.st_ino)


def test_interrupted_transaction_recovers_previous_snapshot(private_dir, tmp_path):
    folder, sid = private_dir
    options = {'operator_sid': sid, 'operational_dirs': [tmp_path / 'operacional']}
    store.write_private_snapshot(folder, json.dumps(snapshot()).encode(), **options)
    identifier = str(uuid.uuid4())
    program = ('import os,sqlite3,sys; c=sqlite3.connect(sys.argv[1],isolation_level=None); '
               'c.execute("PRAGMA journal_mode=PERSIST"); c.execute("BEGIN IMMEDIATE"); '
               'c.execute("INSERT INTO snapshots VALUES (?,?,?,?)",(sys.argv[2],0,"",b"")); os._exit(23)')
    result = subprocess.run([sys.executable, '-I', '-c', program, str(folder / 'homologacao.sqlite'), identifier], capture_output=True)
    assert result.returncode == 23
    assert store.read_private_snapshot(folder, identifier, **options) is None
    assert store.read_private_snapshot(folder, snapshot()['snapshot_id'], **options) == snapshot()
    with sqlite3.connect(folder / 'homologacao.sqlite') as db:
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'


def test_worker_sql_cleanup_before_sqlite(private_dir, tmp_path, monkeypatch, capsys):
    folder, sid = private_dir
    connection = Connection()
    connection.identity = ('engine', 'banco', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    second_connection = Connection()
    second_connection.identity = ('engine', 'banco', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    _prepare_worker(monkeypatch, [connection, second_connection], destination=folder)
    assert supervisor._worker() == 0
    assert connection.rolled_back and connection.closed
    assert second_connection.rolled_back and second_connection.closed
    assert 'fixture_secret' not in capsys.readouterr().out
    assert store.read_private_snapshot(folder, snapshot()['snapshot_id'], operator_sid=sid,
                                       operational_dirs=[tmp_path / 'operacional']) == snapshot()


@pytest.mark.parametrize('failure', ['rollback', 'close'])
def test_worker_sql_cleanup_failure_does_not_create_database(private_dir, monkeypatch, capsys, failure):
    folder, _sid = private_dir
    connection = Connection()
    connection.identity = ('engine', 'banco', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    def fail():
        raise RuntimeError('fixture_secret')
    setattr(connection, failure, fail)
    _prepare_worker(monkeypatch, connection, destination=folder)
    assert supervisor._worker() == 2
    out = capsys.readouterr()
    assert 'fixture_secret' not in out.out + out.err
    assert not (folder / 'homologacao.sqlite').exists()
