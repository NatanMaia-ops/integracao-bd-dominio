import sqlite3
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from integracao_bd_dominio.ingestion_state import IngestionState, IngestionRejected


def test_replay_conflict_and_restart(tmp_path):
    path = tmp_path / 'ingestion.sqlite3'
    state = IngestionState.initialize(path)
    identifier = str(uuid4())
    assert state.reserve('sender', 'a' * 64, identifier, 'b' * 64, 'c' * 64) == 'reserved'
    with pytest.raises(IngestionRejected):
        IngestionState(path).reserve('sender', 'a' * 64, identifier, 'b' * 64, 'c' * 64)
    assert IngestionState(path).reserve('sender', 'd' * 64, identifier, 'b' * 64, 'c' * 64) == 'pending'
    with pytest.raises(IngestionRejected):
        state.reserve('sender', 'e' * 64, identifier, 'f' * 64, 'c' * 64)


def test_concurrent_reservations_are_serialized(tmp_path):
    state = IngestionState.initialize(tmp_path / 'state.sqlite3')
    identifier = str(uuid4())
    def reserve(nonce):
        return state.reserve('sender', nonce, identifier, 'b' * 64, 'c' * 64)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reserve, ['a' * 64, 'd' * 64]))
    assert sorted(results) == ['pending', 'reserved']


def test_capacity_fails_closed_without_erasing_history(tmp_path):
    state = IngestionState.initialize(tmp_path / 'state.sqlite3', max_nonces=1)
    identifier = str(uuid4())
    state.reserve('sender', 'a' * 64, identifier, 'b' * 64, 'c' * 64)
    with pytest.raises(IngestionRejected):
        state.reserve('sender', 'd' * 64, identifier, 'b' * 64, 'c' * 64)
    with sqlite3.connect(state.path) as db:
        assert db.execute('SELECT count(*) FROM nonces').fetchone()[0] == 1


def test_publication_commit_never_implies_publication(tmp_path):
    state = IngestionState.initialize(tmp_path / 'state.sqlite3')
    identifier = str(uuid4())
    state.reserve('sender', 'a' * 64, identifier, 'b' * 64, 'c' * 64)
    assert state.commit_publication(identifier, 'attempt-' + 'd' * 32) == 'committed'
    assert IngestionState(state.path).publication_status(identifier) == ('committed', 'attempt-' + 'd' * 32)
    with pytest.raises(IngestionRejected):
        state.commit_publication(identifier, 'attempt-' + 'e' * 32)
