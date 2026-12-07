import os
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from integracao_bd_dominio import atomic_inbox, incidents, sftp_payload, sync
from integracao_bd_dominio.snapshots import load_snapshot
from test_snapshot_v3_contract import v3


@pytest.fixture
def setup_inbox(tmp_path, monkeypatch):
    if os.name != 'nt':
        pytest.skip('A custódia compartilhada POSIX requer identidades separadas')
    inbox = tmp_path / 'inbox'
    control = tmp_path / 'control'
    inbox.mkdir()
    control.mkdir()
    monkeypatch.setenv('IBD_RECEIVER_STATE_DIR', str(control))
    monkeypatch.setenv('IBD_ALLOW_SNAPSHOT_V3', 'yes')
    incidents.initialize_history(control)
    return inbox, tmp_path / 'panel.sqlite3'


def item():
    value = v3.__wrapped__()
    value['snapshot_id'] = str(uuid4())
    value['generated_at'] = datetime.now(UTC).isoformat()
    return sftp_payload.from_private_snapshot(value, allow_v3=True)


def test_publish_and_import_synthetic_v3(setup_inbox):
    inbox, db = setup_inbox
    payload = item()
    attempt = atomic_inbox.publish(inbox, payload, allow_v3=True)
    assert (attempt / 'ready').read_bytes() == payload.manifest
    assert sync.import_inbox(inbox, db) == 1
    stored = load_snapshot(db, allow_v3=True)
    assert stored['snapshot_id'] == payload.snapshot_id
    assert stored['fonte_aso'] == 'monitoramento_saude'
    assert {row['codi_emp'] for row in stored['certificates']} == {1, 2}


def test_interrupted_preparation_never_publishes(setup_inbox, monkeypatch):
    inbox, db = setup_inbox
    original = atomic_inbox._write
    def interrupted(path, content):
        if path.name.endswith('.manifest.json'):
            raise OSError('interrupção sintética')
        original(path, content)
    monkeypatch.setattr(atomic_inbox, '_write', interrupted)
    with pytest.raises(OSError):
        atomic_inbox.publish(inbox, item(), allow_v3=True)
    assert not list(inbox.glob('attempt-*'))
    assert sync.import_inbox(inbox, db) == 0
    assert load_snapshot(db, allow_v3=True) is None
