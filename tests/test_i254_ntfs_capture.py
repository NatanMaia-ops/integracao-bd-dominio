import json
import os
import sqlite3
import uuid

import pytest
from test_f2_branch_projection import snapshot
from test_ntfs_private_snapshot import private_dir
from test_ntfs_private_sqlite import store


def test_capture_blocks_database_and_journal_replacement(private_dir, tmp_path, monkeypatch):
    folder, sid = private_dir
    options = {'operator_sid': sid, 'operational_dirs': [tmp_path / 'operacional']}
    value = snapshot()
    store.write_private_snapshot(folder, json.dumps(value).encode(), **options)
    original_load = store._load
    attempted = []
    def load(name):
        module = original_load(name)
        if name == 'isolated_sqlite_transactions':
            original = module.read_snapshot
            def read(*args, **kwargs):
                for directory in (folder, tmp_path):
                    with pytest.raises(PermissionError):
                        os.rename(directory, directory.with_name(directory.name + '-moved'))
                for name in ('homologacao.sqlite', 'homologacao.sqlite-journal'):
                    path = folder / name
                    try:
                        os.rename(path, folder / (name + '.renamed'))
                    except PermissionError:
                        pass
                    else:
                        pytest.fail('Renomeação não bloqueada: ' + name)
                    with pytest.raises(PermissionError):
                        os.unlink(path)
                    replacement = tmp_path / ('replacement-' + name)
                    replacement.write_bytes(b'synthetic')
                    with pytest.raises(PermissionError):
                        os.replace(replacement, path)
                    attempted.append(name)
                return original(*args, **kwargs)
            module.read_snapshot = read
        return module
    monkeypatch.setattr(store, '_load', load)
    captured = store.capture_private_payload(folder, value['snapshot_id'], **options)
    assert len(attempted) == 2
    assert json.loads(captured.snapshot) == value
    before = captured.snapshot
    value['companies'].clear()
    assert captured.snapshot == before
    path = folder / 'homologacao.sqlite'
    os.rename(path, folder / 'released.sqlite')
    os.rename(folder / 'released.sqlite', path)


def test_pins_released_when_capture_fails(private_dir, tmp_path, monkeypatch):
    folder, sid = private_dir
    options = {'operator_sid': sid, 'operational_dirs': [tmp_path / 'operacional']}
    value = snapshot()
    store.write_private_snapshot(folder, json.dumps(value).encode(), **options)
    original_load = store._load
    def load(name):
        module = original_load(name)
        if name == 'isolated_sqlite_transactions':
            def fail(*args, **kwargs): raise RuntimeError('falha sintética')
            module.read_snapshot = fail
        return module
    monkeypatch.setattr(store, '_load', load)
    with pytest.raises(RuntimeError):
        store.capture_private_payload(folder, value['snapshot_id'], **options)
    for name in ('homologacao.sqlite', 'homologacao.sqlite-journal'):
        os.rename(folder / name, folder / (name + '.released'))
        os.rename(folder / (name + '.released'), folder / name)


def test_sqlite_concurrent_insert_preserves_snapshot_capture(private_dir, tmp_path, monkeypatch):
    folder, sid = private_dir
    options = {'operator_sid': sid, 'operational_dirs': [tmp_path / 'operacional']}
    value = snapshot()
    store.write_private_snapshot(folder, json.dumps(value).encode(), **options)
    original_load = store._load
    def load(name):
        module = original_load(name)
        if name == 'isolated_sqlite_transactions':
            original = module.read_snapshot
            def read(connection, identifier, **kwargs):
                try:
                    with sqlite3.connect(folder / 'homologacao.sqlite') as other:
                        other.execute('INSERT INTO snapshots VALUES (?, ?, ?, ?)', (str(uuid.uuid4()), 0, '', b''))
                except sqlite3.OperationalError:
                    pass  # O journal protegido pode impedir a escrita concorrente.
                return original(connection, identifier, **kwargs)
            module.read_snapshot = read
        return module
    monkeypatch.setattr(store, '_load', load)
    assert json.loads(store.capture_private_payload(folder, value['snapshot_id'], **options).snapshot) == value
