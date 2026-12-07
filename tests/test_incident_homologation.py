"""Ensaios com processos descartáveis e SQLite sintético em disco."""

import json
import os
import sqlite3
import stat
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from integracao_bd_dominio import incidents, maintenance, sync
from integracao_bd_dominio.snapshots import load_snapshot

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Homologação POSIX")


@pytest.fixture(autouse=True)
def synthetic_receiver_settings(monkeypatch):
    for name in (
        "IBD_RECEIVER_STATE_DIR",
        "IBD_INBOX_OWNER_UID",
        "IBD_INBOX_SENDER_UID",
        "IBD_INBOX_SHARED_GID",
        "IBD_SQLITE_READ_GID",
    ):
        monkeypatch.delenv(name, raising=False)


_CRASH_READER = """
import os, sys
from pathlib import Path
from integracao_bd_dominio import incidents, sync

boundary, inbox, db = sys.argv[1:]
def stop(*args, **kwargs):
    os._exit(79)
if boundary == "before_move":
    sync._quarantine = stop
else:
    incidents.confirm_quarantine = stop
sync.import_inbox(Path(inbox), Path(db))
"""

_CRASH_SQLITE = """
import os, sqlite3, sys

connection = sqlite3.connect(sys.argv[1])
connection.execute("PRAGMA cache_size=2")
connection.execute("BEGIN IMMEDIATE")
connection.execute("UPDATE incidents SET resolution_status='synthetic uncommitted'")
connection.execute("CREATE TABLE scratch (payload BLOB)")
connection.executemany("INSERT INTO scratch VALUES (zeroblob(4096))", [()] * 64)
os._exit(79)
"""


def _crash(code, *args):
    env = {**os.environ, "PYTHONPATH": str(Path(sync.__file__).resolve().parents[1])}
    result = subprocess.run(
        [sys.executable, "-B", "-c", code, *map(str, args)],
        env=env,
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 79, result.stderr.decode(errors="replace")


def _inbox(tmp_path, *, mtime=None):
    """Inbox com intenção de quarentena gravada por receptor anterior à R2.3.4.

    O receptor atual não cria intenções para a raiz; recupera as já gravadas.
    """
    inbox = tmp_path / "inbox"
    inbox.mkdir(mode=0o700)
    incidents.initialize_history(inbox)
    source = inbox / f"{uuid4()}.snapshot.json"
    source.write_bytes(b"synthetic invalid")
    source.chmod(0o600)
    if mtime is not None:
        os.utime(source, (mtime, mtime))
    info = incidents._entry(source)
    incidents.record_incident(
        inbox,
        event_type="rejected",
        file_name=source.name,
        reason_code="invalid_snapshot",
        entry_identity=sync._entry_identity(source, info),
        rename_identity=sync._rename_identity(info),
    )
    return inbox, source, tmp_path / "panel.sqlite3"


@pytest.mark.parametrize("boundary", ["before_move", "after_move"])
def test_real_process_interruption_recovers_lock_and_intent(tmp_path, boundary):
    inbox, source, db = _inbox(tmp_path)
    lock = inbox / ".receiver.lock"
    recovery = inbox / ".receiver.lock.recovery"
    _crash(_CRASH_READER, boundary, inbox, db)
    assert lock.is_file()
    [pending] = incidents.pending_quarantines(inbox)
    destination = inbox / ".quarantine" / pending["destination"]
    assert source.exists() == (boundary == "before_move")
    assert destination.exists() == (boundary == "after_move")
    assert sync.import_inbox(inbox, db) == 0
    [final] = incidents.list_pending_incidents(inbox)
    assert final["event_id"] == pending["event_id"]
    assert final["quarantine_status"] == "confirmed"
    assert final["resolution_status"] == "pending"
    assert not source.exists() and destination.exists()
    assert not lock.exists() and not recovery.exists()


def test_orphan_recovery_marker_requires_operator(tmp_path):
    inbox, source, db = _inbox(tmp_path)
    _crash(_CRASH_READER, "before_move", inbox, db)
    recovery = inbox / ".receiver.lock.recovery"
    _crash(
        "import os, sys; os.open(sys.argv[1], os.O_CREAT | os.O_EXCL, 0o600); os._exit(79)",
        recovery,
    )
    with pytest.raises(RuntimeError, match="simultânea"):
        sync.import_inbox(inbox, db)
    assert recovery.exists() and source.exists()
    assert incidents.pending_quarantines(inbox)
    # O teste é dono dos dois subprocessos e já confirmou que ambos saíram.
    recovery.rename(tmp_path / "preserved-recovery-marker")
    assert sync.import_inbox(inbox, db) == 0
    assert not recovery.exists() and not source.exists()


def test_real_hot_journal_rolls_back_and_history_remains_writable(tmp_path):
    incidents.initialize_history(tmp_path)
    event = incidents.record_incident(
        tmp_path,
        file_name=f"{uuid4()}.snapshot.json",
        event_type="rejected",
        reason_code="invalid_snapshot",
    )
    db = tmp_path / "incidents.sqlite3"
    journal = tmp_path / "incidents.sqlite3-journal"
    _crash(_CRASH_SQLITE, db)
    for path in (db, journal):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert path.stat().st_uid == os.getuid()
    assert journal.stat().st_size > 512
    [row] = incidents.list_pending_incidents(tmp_path)
    assert row["event_id"] == event and row["resolution_status"] == "pending"
    assert not journal.exists()
    incidents.confirm_quarantine(tmp_path, event_id=event)


def test_refuses_insecure_real_journal_before_processing(tmp_path):
    inbox, source, db = _inbox(tmp_path)
    _crash(_CRASH_READER, "before_move", inbox, db)
    _crash(_CRASH_SQLITE, inbox / "incidents.sqlite3")
    journal = inbox / "incidents.sqlite3-journal"
    journal.chmod(0o644)
    with pytest.raises(ValueError, match="permissões inválidas"):
        sync.import_inbox(inbox, db)
    assert source.exists() and journal.exists() and not db.exists()
    journal.chmod(0o600)
    assert sync.import_inbox(inbox, db) == 0
    assert not journal.exists()


def test_rejects_state_below_replaceable_ancestor(tmp_path):
    ancestor = tmp_path / "unsafe"
    ancestor.mkdir()
    state = ancestor / "receiver"
    state.mkdir(mode=0o700)
    ancestor.chmod(0o777)
    try:
        with pytest.raises(ValueError, match="Ancestral"):
            incidents.list_pending_incidents(state)
        assert not (state / "incidents.sqlite3").exists()
    finally:
        ancestor.chmod(0o700)


def test_observable_same_inode_change_keeps_intent_pending(tmp_path, monkeypatch):
    inbox, source, db = _inbox(tmp_path)
    inode = source.stat().st_ino
    replace = os.replace

    def change_then_move(src, dest):
        if src == source:
            with source.open("ab") as stream:
                stream.write(b"changed synthetic")
            assert source.stat().st_ino == inode
        replace(src, dest)

    monkeypatch.setattr(sync.os, "replace", change_then_move)
    assert sync.import_inbox(inbox, db) == 0
    [pending] = incidents.pending_quarantines(inbox)
    assert sync.import_inbox(inbox, db) == 0
    assert incidents.pending_quarantines(inbox) == [pending]
    assert not db.exists()


def test_real_commit_failure_leaves_intent_for_retry(tmp_path, monkeypatch):
    from contextlib import closing

    inbox, source, db = _inbox(tmp_path)
    _crash(_CRASH_READER, "after_move", inbox, db)
    history = inbox / "incidents.sqlite3"
    connect = sqlite3.connect

    def no_wait(*args, **kwargs):
        return connect(*args, **kwargs, timeout=0)

    with closing(connect(history)) as reader:
        reader.execute("BEGIN")
        [event] = reader.execute("SELECT event_id FROM incidents").fetchone()
        with monkeypatch.context() as patch:
            patch.setattr(incidents.sqlite3, "connect", no_wait)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                sync.import_inbox(inbox, db)
    assert not source.exists()
    [pending] = incidents.pending_quarantines(inbox)
    assert pending["event_id"] == event
    assert sync.import_inbox(inbox, db) == 0
    [confirmed] = incidents.list_pending_incidents(inbox)
    assert confirmed["event_id"] == event
    assert confirmed["quarantine_status"] == "confirmed"


def test_operator_preserves_evidence_before_releasing_redelivery(tmp_path):
    inbox, source, db = _inbox(tmp_path, mtime=1)
    _crash(_CRASH_READER, "after_move", inbox, db)
    [pending] = incidents.pending_quarantines(inbox)
    quarantined = inbox / ".quarantine" / pending["destination"]
    payload = json.dumps(
        {
            "snapshot_id": source.name.removesuffix(".snapshot.json"),
            "version": 1,
            "generated_at": datetime.now(UTC).isoformat(),
            "companies": [{"codi_emp": 1, "nome_emp": "Sintetica"}],
            "employees": [],
            "vacations": [],
            "certificates": [],
        }
    )
    source.write_text(payload)
    source.chmod(0o600)
    assert sync.import_inbox(inbox, db) == 0
    assert incidents.pending_quarantines(inbox) == [pending]
    backups = tmp_path / "backups"
    backups.mkdir(mode=0o700)
    assert maintenance.prune_files(inbox, db, backups)["quarantine"] == 0
    assert quarantined.exists() and source.exists()

    # Simula a intervenção autorizada preservando a reentrega e a quarentena.
    evidence = tmp_path / "operator-evidence"
    evidence.mkdir(mode=0o700)
    with sync.exclusive_run(inbox, "receiver"):
        source.rename(evidence / source.name)
    assert sync.import_inbox(inbox, db) == 0
    assert incidents.pending_quarantines(inbox) == []
    assert incidents.list_pending_incidents(inbox)[0]["resolution_status"] == "pending"
    # Desde a R2.3.4 a reentrega exige tentativa isolada e custódia (modo
    # compartilhado em POSIX); um arquivo na raiz não é importado nem movido.
    source.write_text(payload)
    source.chmod(0o600)
    assert sync.import_inbox(inbox, db) == 0
    assert load_snapshot(db) is None
    assert source.read_text() == payload
    assert (evidence / source.name).read_text() == payload
