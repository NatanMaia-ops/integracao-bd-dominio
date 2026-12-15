import os
import sqlite3
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from integracao_bd_dominio import https_client, https_receiver, incidents, sftp_payload, sync
from integracao_bd_dominio.ingestion_delivery_lab import LabDelivery
from integracao_bd_dominio.ingestion_state import IngestionState
from integracao_bd_dominio.ingestion_state import IngestionRejected
from integracao_bd_dominio.snapshots import load_snapshot
from test_snapshot_v3_contract import v3


def test_client_receiver_inbox_import_and_retry(tmp_path, monkeypatch):
    if os.name != 'nt':
        pytest.skip('Layout POSIX requer identidades isoladas')
    inbox, control = tmp_path / 'inbox', tmp_path / 'control'
    inbox.mkdir(); control.mkdir()
    monkeypatch.setenv('IBD_RECEIVER_STATE_DIR', str(control))
    monkeypatch.setenv('IBD_ALLOW_SNAPSHOT_V3', 'yes')
    incidents.initialize_history(control)
    state = IngestionState.initialize(tmp_path / 'state.sqlite3')
    state.migrate_publication()
    delivery = LabDelivery(state, inbox, allow_v3=True)
    client = TestClient(https_receiver._create_app(credentials={('sender', 'key'): (b'x' * 32, {1, 2})}, allow_v3=True, delivery=delivery))
    class Adapter:
        def __init__(self, *args, **kwargs): pass
        def request(self, method, path, body, headers):
            self.response = client.request(method, path, content=body, headers=headers)
        def getresponse(self):
            response = self.response
            class Response:
                status = response.status_code
                def read(self, size): return response.content[:size]
            return Response()
        def close(self): pass
    monkeypatch.setattr(https_client.http.client, 'HTTPSConnection', Adapter)
    value = v3.__wrapped__()
    value['snapshot_id'] = str(uuid4())
    value['generated_at'] = datetime.now(UTC).isoformat()
    item = sftp_payload.from_private_snapshot(value, allow_v3=True)
    def send():
        return https_client._send_blocking(item, url='https://localhost/ingest', sender_id='sender', key_id='key', secret=b'x' * 32, allow_v3=True)
    assert send() == 'published'
    assert IngestionState(state.path).is_published(item.snapshot_id)
    assert send() == 'duplicate'
    assert len(list(inbox.glob('attempt-*'))) == 1
    database = tmp_path / 'panel.sqlite3'
    assert sync.import_inbox(inbox, database) == 1
    assert load_snapshot(database, allow_v3=True)['snapshot_id'] == item.snapshot_id


def test_failed_publication_stays_indeterminate(tmp_path, monkeypatch):
    from integracao_bd_dominio import atomic_inbox
    state = IngestionState.initialize(tmp_path / 'state.sqlite3')
    state.migrate_publication()
    value = v3.__wrapped__()
    item = sftp_payload.from_private_snapshot(value, allow_v3=True)
    delivery = LabDelivery(state, tmp_path, allow_v3=True)
    def fail(*args, **kwargs):
        raise OSError('falha sintética')
    monkeypatch.setattr(atomic_inbox, 'publish', fail)
    with pytest.raises(OSError):
        delivery._deliver(item, 'sender', 'a' * 64)
    reopened = IngestionState(state.path)
    assert not reopened.is_published(item.snapshot_id)
    assert reopened.publication_status(item.snapshot_id)[0] == 'committed'
    with pytest.raises(IngestionRejected):
        LabDelivery(reopened, tmp_path, allow_v3=True)._deliver(item, 'sender', 'b' * 64)


def test_explicit_migration_of_earlier_schema(tmp_path):
    state = IngestionState.initialize(tmp_path / 'old.sqlite3')
    with sqlite3.connect(state.path) as db:
        db.execute('DROP TABLE publication_intents')
    state.migrate_publication()
    with sqlite3.connect(state.path) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 3
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {'publication_intents', 'publication_confirmations'} <= names


def test_reconcile_after_import_before_confirmation(tmp_path, monkeypatch):
    if os.name != 'nt':
        pytest.skip('Layout POSIX requer identidades isoladas')
    inbox, control = tmp_path / 'inbox', tmp_path / 'control'
    inbox.mkdir(); control.mkdir()
    monkeypatch.setenv('IBD_RECEIVER_STATE_DIR', str(control))
    monkeypatch.setenv('IBD_ALLOW_SNAPSHOT_V3', 'yes')
    incidents.initialize_history(control)
    state = IngestionState.initialize(tmp_path / 'state.sqlite3')
    state.migrate_publication()
    value = v3.__wrapped__()
    value['snapshot_id'] = str(uuid4())
    value['generated_at'] = datetime.now(UTC).isoformat()
    item = sftp_payload.from_private_snapshot(value, allow_v3=True)
    def interrupted(*args):
        raise OSError('interrupção sintética')
    monkeypatch.setattr(state, 'confirm_publication', interrupted)
    with pytest.raises(OSError):
        LabDelivery(state, inbox, allow_v3=True)._deliver(item, 'sender', 'a' * 64)
    database = tmp_path / 'panel.sqlite3'
    assert sync.import_inbox(inbox, database) == 1
    reopened = IngestionState(state.path)
    assert LabDelivery(reopened, inbox, allow_v3=True)._deliver(item, 'sender', 'b' * 64) == 'duplicate'
    assert reopened.is_published(item.snapshot_id)
    assert len(list(inbox.glob('attempt-*'))) == 1
    assert load_snapshot(database, allow_v3=True)['snapshot_id'] == item.snapshot_id


def test_missing_attempt_after_import_stays_indeterminate(tmp_path, monkeypatch):
    import shutil
    if os.name != 'nt':
        pytest.skip('Layout POSIX requer identidades isoladas')
    inbox, control = tmp_path / 'inbox', tmp_path / 'control'
    inbox.mkdir(); control.mkdir()
    monkeypatch.setenv('IBD_RECEIVER_STATE_DIR', str(control))
    monkeypatch.setenv('IBD_ALLOW_SNAPSHOT_V3', 'yes')
    incidents.initialize_history(control)
    state = IngestionState.initialize(tmp_path / 'state.sqlite3'); state.migrate_publication()
    value = v3.__wrapped__(); value['generated_at'] = datetime.now(UTC).isoformat()
    item = sftp_payload.from_private_snapshot(value, allow_v3=True)
    def interrupted(*args): raise OSError('interrupção sintética')
    monkeypatch.setattr(state, 'confirm_publication', interrupted)
    with pytest.raises(OSError):
        LabDelivery(state, inbox, allow_v3=True)._deliver(item, 'sender', 'a' * 64)
    database = tmp_path / 'panel.sqlite3'
    assert sync.import_inbox(inbox, database) == 1
    shutil.rmtree(next(inbox.glob('attempt-*')))
    reopened = IngestionState(state.path)
    with pytest.raises(IngestionRejected):
        LabDelivery(reopened, inbox, allow_v3=True)._deliver(item, 'sender', 'b' * 64)
    assert not reopened.is_published(item.snapshot_id)
    assert load_snapshot(database, allow_v3=True)['snapshot_id'] == item.snapshot_id
