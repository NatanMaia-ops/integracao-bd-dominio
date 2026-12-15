import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest

from integracao_bd_dominio import ingestion_state
from integracao_bd_dominio.ingestion_state import IngestionRejected, IngestionState
from integracao_bd_dominio import maintenance


def test_expiry_preserves_legacy_and_blocks_expired_replay(tmp_path, monkeypatch):
    state = IngestionState.initialize(tmp_path / 'state.sqlite3')
    identifier = str(uuid4())
    state.reserve('sender', 'a' * 64, identifier, 'b' * 64, 'c' * 64)
    state.migrate_publication()
    monkeypatch.setattr(ingestion_state.time, 'time', lambda: 10000)
    assert state.reserve('sender', 'd' * 64, identifier, 'b' * 64, 'c' * 64, request_timestamp=10000) == 'pending'
    monkeypatch.setattr(ingestion_state.time, 'time', lambda: 12000)
    assert state.maintain_nonces(retention_seconds=601)['expired_nonces'] == 1
    assert state.maintain_nonces(dry_run=False, retention_seconds=601)['expired_nonces'] == 1
    with pytest.raises(IngestionRejected):
        state.reserve('sender', 'd' * 64, identifier, 'b' * 64, 'c' * 64, request_timestamp=10000)
    with pytest.raises(IngestionRejected):
        state.reserve('sender', 'a' * 64, identifier, 'b' * 64, 'c' * 64, request_timestamp=12000)
    with sqlite3.connect(state.path) as db:
        assert db.execute('SELECT count(*) FROM deliveries').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM nonces').fetchone()[0] == 1
    monkeypatch.setattr(ingestion_state.time, 'time', lambda: 11000)
    with pytest.raises(IngestionRejected): state.maintain_nonces(dry_run=False, retention_seconds=601)


def test_legacy_pruning_is_refused_with_separate_custody(monkeypatch):
    monkeypatch.setenv('IBD_RECEIVER_CUSTODY_DIR', '/synthetic/custody')
    with pytest.raises(ValueError, match='Limpeza legada'):
        maintenance.prune_files('/synthetic/inbox', '/synthetic/panel', '/synthetic/backup')


def test_migration_failure_rolls_back_schema_and_preserves_history(tmp_path):
    state = IngestionState.initialize(tmp_path / 'state.sqlite3')
    identifier = str(uuid4())
    state.reserve('sender', 'a' * 64, identifier, 'b' * 64, 'c' * 64)
    with sqlite3.connect(state.path) as db:
        db.execute('CREATE VIEW retention_clock AS SELECT 1 AS id, 0 AS last_time')
    with pytest.raises(sqlite3.Error): state.migrate_publication()
    with sqlite3.connect(state.path) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM deliveries').fetchone()[0] == 1
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='nonce_expirations'").fetchone()


@pytest.mark.parametrize('previous_version', [1, 2])
def test_migration_preserves_existing_delivery_and_nonce(tmp_path, previous_version):
    state = IngestionState.initialize(tmp_path / 'state.sqlite3')
    identifier = str(uuid4())
    state.reserve('sender', 'a' * 64, identifier, 'b' * 64, 'c' * 64)
    state.commit_publication(identifier, 'attempt-' + 'd' * 32)
    if previous_version == 2:
        with sqlite3.connect(state.path) as db:
            db.execute('CREATE TABLE publication_confirmations (snapshot_id TEXT PRIMARY KEY, attempt TEXT NOT NULL UNIQUE)')
            db.execute('INSERT INTO publication_confirmations VALUES (?, ?)', (identifier, 'attempt-' + 'd' * 32))
            db.execute('PRAGMA user_version=2')
    state.migrate_publication()
    reopened = IngestionState(state.path)
    assert reopened.publication_status(identifier) == ('committed', 'attempt-' + 'd' * 32)
    assert reopened.is_published(identifier) is (previous_version == 2)
    with pytest.raises(IngestionRejected):
        reopened.reserve('sender', 'a' * 64, identifier, 'b' * 64, 'c' * 64)


def test_maintenance_waits_for_transaction_and_preserves_pending(tmp_path, monkeypatch):
    state = IngestionState.initialize(tmp_path / 'state.sqlite3')
    state.migrate_publication()
    monkeypatch.setattr(ingestion_state.time, 'time', lambda: 10000)
    identifier = str(uuid4())
    state.reserve('sender', 'a' * 64, identifier, 'b' * 64, 'c' * 64, request_timestamp=10000)
    attempt = 'attempt-' + 'd' * 32
    state.commit_publication(identifier, attempt)
    locked, release = Event(), Event()
    def transaction():
        with sqlite3.connect(state.path, isolation_level=None) as db:
            db.execute('BEGIN IMMEDIATE')
            locked.set()
            assert release.wait(3)
            db.execute('COMMIT')
    with ThreadPoolExecutor(max_workers=2) as pool:
        worker = pool.submit(transaction)
        assert locked.wait(3)
        maintenance_task = pool.submit(state.maintain_nonces, dry_run=False, retention_seconds=601)
        release.set()
        worker.result()
        assert maintenance_task.result()['expired_nonces'] == 0
    assert IngestionState(state.path).publication_status(identifier) == ('committed', attempt)
    assert not state.is_published(identifier)
