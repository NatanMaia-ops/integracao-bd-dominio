import os

import pytest

from integracao_bd_dominio import sync
from integracao_bd_dominio.snapshots import load_snapshot
from test_attempt_delivery import receiver, attempt, value


@pytest.mark.skipif(
    os.name != "nt",
    reason="Custódia POSIX exige modo compartilhado com identidade separada (ver tests/i255_custody_posix_lab.py)",
)
def test_separate_custody_keeps_incident_control_independent(receiver, tmp_path, monkeypatch):
    inbox, database = receiver
    custody = tmp_path / 'private-custody'
    custody.mkdir(mode=0o700)
    monkeypatch.setenv('IBD_RECEIVER_CUSTODY_DIR', str(custody))
    data = value()
    path = attempt(inbox, data)
    assert sync.import_inbox(inbox, database) == 1
    assert (custody / path.parent.name / 'validated.json').is_file()
    assert not (tmp_path / 'control' / 'custody').exists()
    assert load_snapshot(database)['snapshot_id'] == data['snapshot_id']


@pytest.mark.parametrize('which', ['inbox', 'control'])
def test_rejects_overlapping_custody(receiver, tmp_path, monkeypatch, which):
    inbox, _ = receiver
    target = inbox if which == 'inbox' else tmp_path / 'control'
    monkeypatch.setenv('IBD_RECEIVER_CUSTODY_DIR', str(target))
    with pytest.raises(ValueError):
        sync.receiver_layout(inbox)
