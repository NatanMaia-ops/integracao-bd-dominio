import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest
from test_f2_branch_projection import snapshot

spec = importlib.util.spec_from_file_location('isolated_sqlite_transactions', Path(__file__).resolve().parents[1] / 'scripts' / 'isolated_sqlite_transactions.py')
store = importlib.util.module_from_spec(spec)
spec.loader.exec_module(store)


def test_commit_duplicate_and_corruption(tmp_path):
    with sqlite3.connect(tmp_path / 'synthetic.sqlite', isolation_level=None) as connection:
        store.configure(connection)
        raw = json.dumps(snapshot()).encode()
        identifier = store.insert_snapshot(connection, raw)
        assert store.read_snapshot(connection, identifier) == snapshot()
        with pytest.raises(sqlite3.IntegrityError):
            store.insert_snapshot(connection, raw)
        assert store.read_snapshot(connection, identifier) == snapshot()
        connection.execute('UPDATE snapshots SET payload=? WHERE id=?', (b'corrupt', identifier))
        with pytest.raises(ValueError):
            store.read_snapshot(connection, identifier)


def test_uncommitted_insert_not_visible_and_rollback(tmp_path):
    path = tmp_path / 'synthetic.sqlite'
    with sqlite3.connect(path, isolation_level=None) as writer, sqlite3.connect(path, isolation_level=None) as reader:
        store.configure(writer)
        writer.execute('BEGIN IMMEDIATE')
        writer.execute('INSERT INTO snapshots VALUES (?, ?, ?, ?)', ('uncommitted', 0, '', b''))
        assert store.read_snapshot(reader, 'uncommitted') is None
        writer.execute('ROLLBACK')
        assert store.read_snapshot(reader, 'uncommitted') is None


def test_commit_failure_rolls_back(tmp_path):
    with sqlite3.connect(tmp_path / 'synthetic.sqlite', isolation_level=None) as connection:
        store.configure(connection)
        class FailingCommit:
            @property
            def in_transaction(self):
                return connection.in_transaction
            def execute(self, query, *args):
                if query == 'COMMIT':
                    raise sqlite3.OperationalError('synthetic')
                return connection.execute(query, *args)
        with pytest.raises(sqlite3.OperationalError):
            store.insert_snapshot(FailingCommit(), json.dumps(snapshot()).encode())
        assert not connection.in_transaction
        assert store.read_snapshot(connection, snapshot()['snapshot_id']) is None
