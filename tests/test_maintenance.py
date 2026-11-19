"""Backup e retenção usando apenas SQLite e snapshots sintéticos."""

import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from integracao_bd_dominio import maintenance, sync
from integracao_bd_dominio.incidents import initialize_history
from integracao_bd_dominio.snapshots import import_snapshot, load_snapshot


def sample(*, generated_at=None):
    return {
        "snapshot_id": str(uuid4()),
        "version": 1,
        "generated_at": (generated_at or datetime.now(UTC)).isoformat(),
        "companies": [{"codi_emp": 1, "nome_emp": "Empresa Sintética"}],
        "employees": [],
        "vacations": [],
        "certificates": [],
    }


def folders(tmp_path):
    inbox = tmp_path / "inbox"
    backups = tmp_path / "backups"
    inbox.mkdir(mode=0o700)
    backups.mkdir(mode=0o700)
    if os.name != "nt":
        inbox.chmod(0o700)
        backups.chmod(0o700)
    initialize_history(inbox)
    return inbox, backups, tmp_path / "panel.sqlite3"


def private_text(path, text="synthetic"):
    path.write_text(text)
    if os.name != "nt":
        path.chmod(0o600)


def age(path, days):
    timestamp = (datetime.now(UTC) - timedelta(days=days)).timestamp()
    os.utime(path, (timestamp, timestamp))


def backup_set(tmp_path, *, old_valid=1, recent_valid=0, recent_corrupt=0):
    inbox, backups, db = folders(tmp_path)
    import_snapshot(db, sample())
    old = [maintenance.backup_sqlite(db, backups) for _ in range(old_valid)]
    for path in old:
        age(path, 120)
    recent = [maintenance.backup_sqlite(db, backups) for _ in range(recent_valid)]
    corrupt = [maintenance.backup_sqlite(db, backups) for _ in range(recent_corrupt)]
    for path in corrupt:
        path.write_bytes(b"invalid synthetic backup")
    return inbox, backups, db, old, recent, corrupt


def test_backup_restore_and_pre_restore_copy(tmp_path):
    inbox, backups, db = folders(tmp_path)
    first = sample(generated_at=datetime.now(UTC) - timedelta(minutes=2))
    second = sample(generated_at=datetime.now(UTC) - timedelta(minutes=1))
    import_snapshot(db, first)
    backup = maintenance.backup_sqlite(db, backups)
    assert load_snapshot(backup)["snapshot_id"] == first["snapshot_id"]
    assert maintenance.backup_sqlite(db, backups) != backup
    import_snapshot(db, second)
    with pytest.raises(ValueError, match="confirmação"):
        maintenance.restore_sqlite(backup, db, backups, inbox)
    maintenance.restore_sqlite(backup, db, backups, inbox, offline_confirmed=True)
    assert load_snapshot(db)["snapshot_id"] == first["snapshot_id"]
    if os.name != "nt":
        assert stat.S_IMODE(db.stat().st_mode) == 0o600
    assert any(
        load_snapshot(path)["snapshot_id"] == second["snapshot_id"]
        for path in backups.glob("*.sqlite3")
    )


@pytest.mark.skipif(os.name == "nt", reason="Permissões POSIX")
def test_restore_applies_group_policy_but_backups_remain_private(tmp_path, monkeypatch):
    gid = os.getgid()
    if gid <= 0:
        pytest.skip("GID atual não é positivo")
    inbox, backups, db = folders(tmp_path)
    first = sample(generated_at=datetime.now(UTC) - timedelta(minutes=2))
    second = sample(generated_at=datetime.now(UTC) - timedelta(minutes=1))
    monkeypatch.delenv("IBD_SQLITE_READ_GID", raising=False)
    import_snapshot(db, first)
    saved = maintenance.backup_sqlite(db, backups)
    import_snapshot(db, second)
    monkeypatch.setenv("IBD_SQLITE_READ_GID", str(gid))
    maintenance.restore_sqlite(saved, db, backups, inbox, offline_confirmed=True)
    assert load_snapshot(db)["snapshot_id"] == first["snapshot_id"]
    assert db.stat().st_gid == gid
    assert stat.S_IMODE(db.stat().st_mode) == 0o640
    assert all(
        stat.S_IMODE(path.stat().st_mode) == 0o600 for path in backups.glob("*.sqlite3")
    )


def test_restore_permission_failure_keeps_current_database(tmp_path, monkeypatch):
    inbox, backups, db = folders(tmp_path)
    first = sample(generated_at=datetime.now(UTC) - timedelta(minutes=2))
    second = sample(generated_at=datetime.now(UTC) - timedelta(minutes=1))
    import_snapshot(db, first)
    saved = maintenance.backup_sqlite(db, backups)
    import_snapshot(db, second)
    monkeypatch.setattr(
        maintenance,
        "apply_sqlite_permissions",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(PermissionError("synthetic")),
    )
    with pytest.raises(PermissionError):
        maintenance.restore_sqlite(saved, db, backups, inbox, offline_confirmed=True)
    assert load_snapshot(db)["snapshot_id"] == second["snapshot_id"]
    assert load_snapshot(saved)["snapshot_id"] == first["snapshot_id"]
    assert not list(db.parent.glob(".backup-*.tmp"))


def test_backup_failure_preserves_sqlite_and_previous_backup(tmp_path, monkeypatch):
    _, backups, db = folders(tmp_path)
    data = sample()
    import_snapshot(db, data)
    previous = maintenance.backup_sqlite(db, backups)
    monkeypatch.setattr(
        maintenance.os, "link", lambda *_: (_ for _ in ()).throw(FileExistsError())
    )
    with pytest.raises(FileExistsError):
        maintenance.backup_sqlite(db, backups)
    assert load_snapshot(db)["snapshot_id"] == data["snapshot_id"]
    assert load_snapshot(previous)["snapshot_id"] == data["snapshot_id"]
    assert list(backups.glob(".backup-*")) == []


def test_restore_copy_failure_preserves_current_database(tmp_path, monkeypatch):
    inbox, backups, db = folders(tmp_path)
    first = sample(generated_at=datetime.now(UTC) - timedelta(minutes=2))
    second = sample(generated_at=datetime.now(UTC) - timedelta(minutes=1))
    import_snapshot(db, first)
    backup = maintenance.backup_sqlite(db, backups)
    import_snapshot(db, second)
    monkeypatch.setattr(
        maintenance,
        "_copy_sqlite",
        lambda *_: (_ for _ in ()).throw(OSError("simulated")),
    )
    with pytest.raises(OSError):
        maintenance.restore_sqlite(backup, db, backups, inbox, offline_confirmed=True)
    assert load_snapshot(db)["snapshot_id"] == second["snapshot_id"]


def test_restore_rejects_unapproved_path_and_active_receiver(tmp_path):
    inbox, backups, db = folders(tmp_path)
    data = sample()
    import_snapshot(db, data)
    backup = maintenance.backup_sqlite(db, backups)
    with pytest.raises(ValueError, match="fora do diretório"):
        maintenance.restore_sqlite(db, db, backups, inbox, offline_confirmed=True)
    with (
        sync.exclusive_run(inbox, "receiver"),
        pytest.raises(RuntimeError, match="simultânea"),
    ):
        maintenance.restore_sqlite(backup, db, backups, inbox, offline_confirmed=True)
    assert load_snapshot(db)["snapshot_id"] == data["snapshot_id"]


def test_retention_keeps_current_latest_and_unrecognized_files(tmp_path):
    inbox, backups, db = folders(tmp_path)
    current = sample()
    import_snapshot(db, current)
    old_protected = inbox / f"{current['snapshot_id']}.snapshot.json"
    old_delete = inbox / f"{uuid4()}.snapshot.json"
    latest = inbox / f"{uuid4()}.snapshot.json"
    for path in (old_protected, old_delete, latest):
        private_text(path)
    cutoff = (datetime.now(UTC) - timedelta(days=50)).timestamp()
    for path in (old_protected, old_delete):
        os.utime(path, (cutoff, cutoff))
    unrelated = inbox / "other.txt"
    private_text(unrelated, "leave")
    counts = maintenance.prune_files(
        inbox, db, backups, policy=maintenance.RetentionPolicy(30, 14, 90, 2)
    )
    assert counts["snapshots"] == 1
    assert old_protected.exists() and latest.exists() and unrelated.exists()
    assert not old_delete.exists()


def test_retention_skips_active_lock(tmp_path):
    inbox, backups, db = folders(tmp_path)
    import_snapshot(db, sample())
    with (
        sync.exclusive_run(inbox, "receiver"),
        pytest.raises(RuntimeError, match="simultânea"),
    ):
        maintenance.prune_files(inbox, db, backups)


def test_retention_quarantine_and_backups_keep_minimum(tmp_path):
    inbox, backups, db = folders(tmp_path)
    import_snapshot(db, sample())
    quarantine = inbox / ".quarantine"
    quarantine.mkdir(mode=0o700)
    if os.name != "nt":
        quarantine.chmod(0o700)
    invalid = quarantine / f"{uuid4()}.snapshot.json.{uuid4().hex}.invalid"
    private_text(invalid)
    old = (datetime.now(UTC) - timedelta(days=120)).timestamp()
    os.utime(invalid, (old, old))
    saved = [maintenance.backup_sqlite(db, backups) for _ in range(3)]
    for path in saved:
        os.utime(path, (old, old))
    counts = maintenance.prune_files(inbox, db, backups)
    assert counts["quarantine"] == 1
    assert counts["backups"] == 1
    assert len(list(backups.glob("*.sqlite3"))) == 2
    assert load_snapshot(db) is not None


def test_retention_keeps_two_recent_intact_backups(tmp_path):
    inbox, backups, db, old, recent, _ = backup_set(
        tmp_path, old_valid=1, recent_valid=2
    )
    counts = maintenance.prune_files(inbox, db, backups)
    assert counts["backups"] == 1
    assert not old[0].exists()
    assert all(path.exists() for path in recent)


def test_corrupt_recent_backups_cannot_displace_old_intact_backup(tmp_path):
    inbox, backups, db, old, _, corrupt = backup_set(
        tmp_path, old_valid=1, recent_corrupt=2
    )
    counts = maintenance.prune_files(inbox, db, backups)
    assert counts["backups"] == 0
    assert old[0].exists()
    assert all(path.exists() for path in corrupt)


def test_only_one_intact_backup_is_kept_regardless_of_age(tmp_path):
    inbox, backups, db, old, _, _ = backup_set(tmp_path, old_valid=1)
    assert maintenance.prune_files(inbox, db, backups)["backups"] == 0
    assert old[0].exists()


def test_all_corrupt_backups_are_retained_for_review(tmp_path):
    inbox, backups, db, old, _, corrupt = backup_set(
        tmp_path, old_valid=1, recent_corrupt=2
    )
    old[0].write_bytes(b"invalid synthetic backup")
    assert maintenance.prune_files(inbox, db, backups)["backups"] == 0
    assert all(path.exists() for path in old + corrupt)


def test_verification_failure_prevents_all_retention_deletions(tmp_path, monkeypatch):
    inbox, backups, db, old, recent, _ = backup_set(
        tmp_path, old_valid=1, recent_valid=2
    )
    expired_snapshot = inbox / f"{uuid4()}.snapshot.json"
    private_text(expired_snapshot)
    age(expired_snapshot, 50)
    original = maintenance._check_sqlite

    def interrupted(path):
        if path == recent[1]:
            raise OSError("synthetic read failure")
        original(path)

    monkeypatch.setattr(maintenance, "_check_sqlite", interrupted)
    with pytest.raises(OSError):
        maintenance.prune_files(inbox, db, backups)
    assert expired_snapshot.exists()
    assert all(path.exists() for path in old + recent)


def test_deletion_failure_preserves_protected_backups(tmp_path, monkeypatch):
    inbox, backups, db, old, recent, _ = backup_set(
        tmp_path, old_valid=1, recent_valid=2
    )
    original = Path.unlink

    def denied(path, *args, **kwargs):
        if path == old[0]:
            raise PermissionError("synthetic delete failure")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", denied)
    with pytest.raises(PermissionError):
        maintenance.prune_files(inbox, db, backups)
    assert all(path.exists() for path in old + recent)


def test_retention_rejects_backup_symlink_without_touching_target(tmp_path):
    inbox, backups, db, old, recent, _ = backup_set(
        tmp_path, old_valid=1, recent_valid=2
    )
    outside = tmp_path / "outside.sqlite3"
    outside.write_bytes(b"synthetic external data")
    link = backups / f"panel-20200101T000000Z-{uuid4()}.sqlite3"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlink unavailable in this environment")
    with pytest.raises(ValueError, match="fora do diretório"):
        maintenance.prune_files(inbox, db, backups)
    assert outside.read_bytes() == b"synthetic external data"
    assert all(path.exists() for path in old + recent)


def test_retention_rejects_symlink_detection_before_deletion(tmp_path, monkeypatch):
    inbox, backups, db, old, recent, _ = backup_set(
        tmp_path, old_valid=1, recent_valid=2
    )
    original = Path.is_symlink

    def detected(path):
        return path == recent[0] or original(path)

    monkeypatch.setattr(Path, "is_symlink", detected)
    with pytest.raises(ValueError, match="fora do diretório"):
        maintenance.prune_files(inbox, db, backups)
    assert all(path.exists() for path in old + recent)


def test_corrupt_restore_keeps_current_sqlite(tmp_path):
    inbox, backups, db, old, _, _ = backup_set(tmp_path, old_valid=1)
    current_id = load_snapshot(db)["snapshot_id"]
    old[0].write_bytes(b"invalid synthetic backup")
    with pytest.raises(ValueError, match="inválido"):
        maintenance.restore_sqlite(old[0], db, backups, inbox, offline_confirmed=True)
    assert load_snapshot(db)["snapshot_id"] == current_id


def test_invalid_backup_directory_inside_repo():
    with pytest.raises(ValueError):
        maintenance.backup_sqlite(Path(__file__), Path(__file__).parent)


@pytest.mark.skipif(
    os.name == "nt", reason="Permissões POSIX não estão disponíveis no Windows"
)
def test_backup_directory_rejects_weak_permissions(tmp_path):
    backups = tmp_path / "backups"
    backups.mkdir(mode=0o755)
    backups.chmod(0o755)
    with pytest.raises(ValueError, match="Permissões"):
        maintenance.backup_sqlite(tmp_path / "db.sqlite3", backups)


@pytest.mark.skipif(
    os.name == "nt", reason="Permissões POSIX não estão disponíveis no Windows"
)
def test_inbox_rejects_weak_permissions(tmp_path):
    inbox, backups, db = folders(tmp_path)
    inbox.chmod(0o755)
    with pytest.raises(ValueError, match="Proprietário ou permissões"):
        maintenance.prune_files(inbox, db, backups)


def test_incident_admin_cli_holds_lock_and_restores_pending_intent(
    tmp_path, monkeypatch
):
    import json
    import sys
    from uuid import uuid4

    from integracao_bd_dominio import incidents

    inbox = tmp_path / "inbox"
    backups = tmp_path / "history-backups"
    inbox.mkdir(mode=0o700)
    backups.mkdir(mode=0o700)

    def run(command, *args):
        monkeypatch.setattr(
            sys, "argv", ["maintenance", command, "--inbox", str(inbox), *args]
        )
        maintenance.main()

    with (
        maintenance.exclusive_run(inbox, "receiver"),
        pytest.raises(SystemExit, match="Manutenção falhou"),
    ):
        run("init-incidents")
    assert not (inbox / "incidents.sqlite3").exists()
    run("init-incidents")
    event = incidents.record_incident(
        inbox,
        file_name=f"{uuid4()}.snapshot.json",
        event_type="rejected",
        reason_code="invalid_snapshot",
        entry_identity="synthetic-entry",
        rename_identity="synthetic-destination",
    )
    expected = incidents.pending_quarantines(inbox)
    assert expected[0]["event_id"] == event
    with pytest.raises(SystemExit, match="Manutenção falhou"):
        run("backup-incidents", "--backup-dir", str(inbox))
    run("backup-incidents", "--backup-dir", str(backups))
    [bundle] = backups.iterdir()
    manifest = json.loads((bundle / "manifest.json").read_text())
    args = (
        "--backup-dir",
        str(backups),
        "--bundle",
        bundle.name,
        "--history-id",
        manifest["history_id"],
        "--offline-confirmed",
    )
    with pytest.raises(SystemExit):
        run("restore-incidents", *args)
    with pytest.raises(SystemExit, match="Manutenção falhou"):
        run("restore-incidents", *args, "--reconciled")
    assert incidents.pending_quarantines(inbox) == expected
    (inbox / "incidents.sqlite3").rename(tmp_path / "preserved.sqlite3")
    (inbox / "incidents.initialized").rename(tmp_path / "preserved.marker")
    run("restore-incidents", *args, "--reconciled")
    assert incidents.pending_quarantines(inbox) == expected


@pytest.mark.parametrize("failure", ["hash", "uuid", "orphan", "partial"])
def test_incident_restore_refuses_inconsistent_artifacts(tmp_path, failure):
    from uuid import uuid4

    from integracao_bd_dominio import incidents

    state = tmp_path / "receiver"
    backups = tmp_path / "history-backups"
    state.mkdir(mode=0o700)
    backups.mkdir(mode=0o700)
    identity = incidents.initialize_history(state)
    bundle = incidents.backup_history(state, backups)
    db = state / "incidents.sqlite3"
    db.unlink()
    if failure == "hash":
        with (bundle / db.name).open("ab") as stream:
            stream.write(b"synthetic tamper")
    elif failure == "uuid":
        identity = str(uuid4())
    elif failure == "orphan":
        journal = state / "incidents.sqlite3-journal"
        journal.write_bytes(b"synthetic journal")
        journal.chmod(0o600)
    else:
        (bundle / "manifest.json").unlink()
    with pytest.raises(ValueError):
        incidents.restore_history(
            state,
            backups,
            bundle.name,
            history_id=identity,
            offline_confirmed=True,
            reconciled=True,
        )
    assert not db.exists()
    assert (state / "incidents.initialized").exists()


def test_interrupted_incident_restore_keeps_operation_blocked(tmp_path, monkeypatch):
    from integracao_bd_dominio import incidents

    state = tmp_path / "receiver"
    backups = tmp_path / "history-backups"
    state.mkdir(mode=0o700)
    backups.mkdir(mode=0o700)
    identity = incidents.initialize_history(state)
    bundle = incidents.backup_history(state, backups)
    (state / "incidents.sqlite3").unlink()
    (state / "incidents.initialized").unlink()

    def fail(*args):
        raise OSError("synthetic marker failure")

    with monkeypatch.context() as patch:
        patch.setattr(incidents, "_publish_marker", fail)
        with pytest.raises(OSError, match="synthetic"):
            incidents.restore_history(
                state,
                backups,
                bundle.name,
                history_id=identity,
                offline_confirmed=True,
                reconciled=True,
            )
    assert (state / "incidents.sqlite3").exists()
    with pytest.raises(ValueError, match="Metadados"):
        incidents.pending_quarantines(state)
    incidents.adopt_history(state, offline_confirmed=True, resume_identity=identity)
    assert incidents.pending_quarantines(state) == []
