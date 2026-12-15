import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from integracao_bd_dominio.incidents import (
    adopt_history,
    initialize_history,
    list_pending_incidents,
    record_incident,
)


def test_incident_persists_between_connections(tmp_path):
    state = tmp_path / "receiver"
    state.mkdir(mode=0o700)
    state.chmod(0o700)

    initialize_history(state)
    filename = f"{uuid4()}.snapshot.json"

    event_id = record_incident(
        state,
        event_type="rejected",
        file_name=filename,
        reason_code="invalid_snapshot",
    )

    incidents = list_pending_incidents(state)

    assert len(incidents) == 1
    assert incidents[0]["event_id"] == event_id
    assert incidents[0]["file_name"] == filename
    assert incidents[0]["event_type"] == "rejected"
    assert incidents[0]["reason_code"] == "invalid_snapshot"
    assert incidents[0]["resolution_status"] == "pending"


def test_rejects_invalid_incident_type(tmp_path):
    import pytest

    state = tmp_path / "receiver"
    state.mkdir()

    with pytest.raises(ValueError, match="Tipo de incidente"):
        record_incident(
            state,
            event_type="unknown",
            file_name=f"{uuid4()}.snapshot.json",
            reason_code="invalid_snapshot",
        )

    assert not (state / "incidents.sqlite3").exists()


def test_rejects_invalid_reason_code(tmp_path):
    import pytest

    state = tmp_path / "receiver"
    state.mkdir()

    with pytest.raises(ValueError, match="Código de motivo"):
        record_incident(
            state,
            event_type="rejected",
            file_name=f"{uuid4()}.snapshot.json",
            reason_code="untrusted_reason",
        )

    assert not (state / "incidents.sqlite3").exists()


def test_rejects_invalid_filename(tmp_path):
    import pytest

    state = tmp_path / "receiver"
    state.mkdir()

    with pytest.raises(ValueError, match="Nome de snapshot"):
        record_incident(
            state,
            event_type="rejected",
            file_name="../unexpected.snapshot.json",
            reason_code="invalid_snapshot",
        )

    assert not (state / "incidents.sqlite3").exists()


def test_multiple_incidents_persist(tmp_path):
    state = tmp_path / "receiver"
    state.mkdir(mode=0o700)
    state.chmod(0o700)

    initialize_history(state)
    first = record_incident(
        state,
        event_type="rejected",
        file_name=f"{uuid4()}.snapshot.json",
        reason_code="invalid_snapshot",
    )

    second = record_incident(
        state,
        event_type="inspection_required",
        file_name=f"{uuid4()}.snapshot.json",
        reason_code="unsafe_entry",
    )

    incidents = list_pending_incidents(state)

    assert len(incidents) == 2
    assert {item["event_id"] for item in incidents} == {first, second}
    assert all(item["resolution_status"] == "pending" for item in incidents)


def test_rejects_missing_state_directory(tmp_path):
    import pytest

    state = tmp_path / "receiver"

    with pytest.raises(ValueError, match="Diretório de estado"):
        record_incident(
            state,
            event_type="rejected",
            file_name=f"{uuid4()}.snapshot.json",
            reason_code="invalid_snapshot",
        )

    assert not state.exists()


def test_rejects_database_path_that_is_directory(tmp_path):
    import pytest

    state = tmp_path / "receiver"
    state.mkdir()

    database = state / "incidents.sqlite3"
    database.mkdir()

    with pytest.raises((ValueError, OSError)):
        record_incident(
            state,
            event_type="rejected",
            file_name=f"{uuid4()}.snapshot.json",
            reason_code="invalid_snapshot",
        )

    assert database.is_dir()


def test_rejects_symlink_database(tmp_path):
    import pytest

    state = tmp_path / "receiver"
    state.mkdir(mode=0o700)
    state.chmod(0o700)

    target = tmp_path / "external.sqlite3"
    target.write_bytes(b"conteudo externo")

    database = state / "incidents.sqlite3"

    try:
        database.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("Criação de symlink indisponível")

    with pytest.raises(ValueError, match="link simbólico"):
        record_incident(
            state,
            event_type="rejected",
            file_name=f"{uuid4()}.snapshot.json",
            reason_code="invalid_snapshot",
        )

    assert target.read_bytes() == b"conteudo externo"


def test_rejects_insecure_existing_database_permissions(tmp_path):
    import os
    import stat

    import pytest

    if os.name == "nt":
        pytest.skip("Permissões POSIX exigidas")

    state = tmp_path / "receiver"
    state.mkdir(mode=0o700)

    database = state / "incidents.sqlite3"
    database.write_bytes(b"arquivo preexistente")
    database.chmod(0o644)

    with pytest.raises(ValueError, match="permissões"):
        record_incident(
            state,
            event_type="rejected",
            file_name=f"{uuid4()}.snapshot.json",
            reason_code="invalid_snapshot",
        )

    assert stat.S_IMODE(database.stat().st_mode) == 0o644


def test_rejects_insecure_state_directory_permissions(tmp_path):
    import os
    import stat

    import pytest

    if os.name == "nt":
        pytest.skip("Permissões POSIX exigidas")

    state = tmp_path / "receiver"
    state.mkdir(mode=0o700)
    state.chmod(0o755)

    with pytest.raises(ValueError, match="permissões"):
        record_incident(
            state,
            event_type="rejected",
            file_name=f"{uuid4()}.snapshot.json",
            reason_code="invalid_snapshot",
        )

    assert stat.S_IMODE(state.stat().st_mode) == 0o755
    assert not (state / "incidents.sqlite3").exists()


def test_initialization_failure_closes_connection(tmp_path, monkeypatch):
    import sqlite3
    from unittest.mock import Mock

    import pytest

    from integracao_bd_dominio import incidents

    state = tmp_path / "receiver"
    state.mkdir(mode=0o700)
    if __import__("os").name != "nt":
        state.chmod(0o700)

    connection = Mock()
    connection.execute.side_effect = sqlite3.OperationalError(
        "falha sintetica de inicializacao"
    )

    monkeypatch.setattr(
        incidents.sqlite3,
        "connect",
        Mock(return_value=connection),
    )

    with pytest.raises(
        sqlite3.OperationalError,
        match="falha sintetica de inicializacao",
    ):
        incidents.initialize_history(state)

    assert not list(state.iterdir())
    connection.close.assert_called_once_with()
    connection.commit.assert_not_called()


def test_initialization_commit_failure_closes_connection(tmp_path, monkeypatch):
    import os
    import sqlite3
    from unittest.mock import MagicMock, Mock

    import pytest

    from integracao_bd_dominio import incidents

    state = tmp_path / "receiver"
    state.mkdir(mode=0o700)
    if os.name != "nt":
        state.chmod(0o700)

    connection = MagicMock()
    connection.execute.return_value.fetchone.return_value = ("delete",)
    monkeypatch.setattr(incidents, "_migrate", Mock(return_value=str(uuid4())))
    connection.__exit__.side_effect = sqlite3.OperationalError(
        "falha sintetica no commit"
    )

    monkeypatch.setattr(
        incidents.sqlite3,
        "connect",
        Mock(return_value=connection),
    )

    with pytest.raises(sqlite3.OperationalError, match="falha sintetica no commit"):
        incidents.initialize_history(state)

    connection.__exit__.assert_called_once_with(None, None, None)
    assert not list(state.iterdir())
    connection.close.assert_called_once_with()


def test_new_rejection_starts_with_pending_quarantine(tmp_path):
    state = tmp_path / "receiver"
    state.mkdir(mode=0o700)

    import os

    if os.name != "nt":
        state.chmod(0o700)

    initialize_history(state)
    event_id = record_incident(
        state,
        event_type="rejected",
        file_name=f"{uuid4()}.snapshot.json",
        reason_code="invalid_snapshot",
    )

    incidents = list_pending_incidents(state)

    assert len(incidents) == 1
    assert incidents[0]["event_id"] == event_id
    assert incidents[0]["quarantine_status"] == "pending"
    assert incidents[0]["resolution_status"] == "pending"


def test_inspection_required_does_not_schedule_quarantine(tmp_path):
    import os

    state = tmp_path / "receiver"
    state.mkdir(mode=0o700)

    if os.name != "nt":
        state.chmod(0o700)

    initialize_history(state)
    event_id = record_incident(
        state,
        event_type="inspection_required",
        file_name=f"{uuid4()}.snapshot.json",
        reason_code="unsafe_entry",
    )

    incidents = list_pending_incidents(state)

    assert len(incidents) == 1
    assert incidents[0]["event_id"] == event_id
    assert incidents[0]["event_type"] == "inspection_required"
    assert incidents[0]["quarantine_status"] == "not_applicable"
    assert incidents[0]["resolution_status"] == "pending"


def test_confirm_quarantine_preserves_pending_resolution(tmp_path):
    import os

    from integracao_bd_dominio.incidents import confirm_quarantine

    state = tmp_path / "receiver"
    state.mkdir(mode=0o700)
    if os.name != "nt":
        state.chmod(0o700)

    initialize_history(state)
    event_id = record_incident(
        state,
        event_type="rejected",
        file_name=f"{uuid4()}.snapshot.json",
        reason_code="invalid_snapshot",
    )

    confirm_quarantine(state, event_id=event_id)

    incidents = list_pending_incidents(state)

    assert len(incidents) == 1
    assert incidents[0]["event_id"] == event_id
    assert incidents[0]["quarantine_status"] == "confirmed"
    assert incidents[0]["resolution_status"] == "pending"


def test_confirm_quarantine_rejects_unknown_id(tmp_path):
    import os

    import pytest

    from integracao_bd_dominio.incidents import confirm_quarantine

    state = tmp_path / "receiver"
    state.mkdir(mode=0o700)
    if os.name != "nt":
        state.chmod(0o700)

    initialize_history(state)
    with pytest.raises(ValueError, match="inexistente ou transição"):
        confirm_quarantine(state, event_id=str(uuid4()))


def test_confirm_quarantine_rejects_malformed_id(tmp_path):
    import os

    import pytest

    from integracao_bd_dominio.incidents import confirm_quarantine

    state = tmp_path / "receiver"
    state.mkdir(mode=0o700)
    if os.name != "nt":
        state.chmod(0o700)

    with pytest.raises(ValueError, match="Identificador"):
        confirm_quarantine(state, event_id="identificador-invalido")


def test_confirm_quarantine_rejects_non_string_id(tmp_path):
    import os

    import pytest

    from integracao_bd_dominio.incidents import confirm_quarantine

    state = tmp_path / "receiver"
    state.mkdir(mode=0o700)
    if os.name != "nt":
        state.chmod(0o700)

    with pytest.raises(TypeError, match="Identificador"):
        confirm_quarantine(state, event_id=123)


def test_confirm_quarantine_rejects_inspection_required(tmp_path):
    import os

    import pytest

    from integracao_bd_dominio.incidents import confirm_quarantine

    state = tmp_path / "receiver"
    state.mkdir(mode=0o700)
    if os.name != "nt":
        state.chmod(0o700)

    initialize_history(state)
    event_id = record_incident(
        state,
        event_type="inspection_required",
        file_name=f"{uuid4()}.snapshot.json",
        reason_code="unsafe_entry",
    )

    with pytest.raises(ValueError, match="transição"):
        confirm_quarantine(state, event_id=event_id)

    incidents = list_pending_incidents(state)
    assert incidents[0]["quarantine_status"] == "not_applicable"


def test_confirm_quarantine_rejects_repeated_confirmation(tmp_path):
    import os

    import pytest

    from integracao_bd_dominio.incidents import confirm_quarantine

    state = tmp_path / "receiver"
    state.mkdir(mode=0o700)
    if os.name != "nt":
        state.chmod(0o700)

    initialize_history(state)
    event_id = record_incident(
        state,
        event_type="rejected",
        file_name=f"{uuid4()}.snapshot.json",
        reason_code="invalid_snapshot",
    )

    confirm_quarantine(state, event_id=event_id)

    with pytest.raises(ValueError, match="transição"):
        confirm_quarantine(state, event_id=event_id)

    incidents = list_pending_incidents(state)
    assert len(incidents) == 1
    assert incidents[0]["quarantine_status"] == "confirmed"


def test_migrates_unversioned_history_without_inventing_evidence(tmp_path):
    import sqlite3
    from contextlib import closing

    event = str(uuid4())
    db = tmp_path / "incidents.sqlite3"
    with closing(sqlite3.connect(db)) as connection, connection:
        connection.execute(
            """
            CREATE TABLE incidents (
                event_id TEXT PRIMARY KEY, occurred_at TEXT NOT NULL,
                event_type TEXT NOT NULL, file_name TEXT NOT NULL,
                reason_code TEXT NOT NULL, quarantine_status TEXT NOT NULL,
                resolution_status TEXT NOT NULL, resolved_at TEXT
            )
            """
        )
        connection.execute(
            "INSERT INTO incidents VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
            (
                event,
                "2026-01-01",
                "rejected",
                f"{uuid4()}.snapshot.json",
                "invalid_snapshot",
                "pending",
                "pending",
            ),
        )
    db.chmod(0o600)

    from integracao_bd_dominio.incidents import pending_quarantines

    with pytest.raises(ValueError):
        pending_quarantines(tmp_path)
    adopt_history(tmp_path, offline_confirmed=True)
    assert pending_quarantines(tmp_path) == []
    [row] = list_pending_incidents(tmp_path)
    assert row["event_id"] == event
    assert row["destination"] is None
    assert row["quarantine_status"] == "pending"
    with closing(sqlite3.connect(db)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (2,)


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
def test_rejects_unsafe_auxiliary_before_sqlite_open(tmp_path, monkeypatch, suffix):
    from unittest.mock import Mock

    from integracao_bd_dominio import incidents

    auxiliary = tmp_path / f"incidents.sqlite3{suffix}"
    auxiliary.mkdir()
    connect = Mock()
    monkeypatch.setattr(incidents.sqlite3, "connect", connect)
    with pytest.raises(ValueError):
        list_pending_incidents(tmp_path)
    connect.assert_not_called()
    assert auxiliary.is_dir()


def test_database_hard_link_is_refused_before_open(tmp_path, monkeypatch):
    import os
    from unittest.mock import Mock

    from integracao_bd_dominio import incidents

    external = tmp_path / "original"
    external.write_bytes(b"synthetic")
    external.chmod(0o600)
    os.link(external, tmp_path / "incidents.sqlite3")
    connect = Mock()
    monkeypatch.setattr(incidents.sqlite3, "connect", connect)
    with pytest.raises(ValueError, match="regular"):
        list_pending_incidents(tmp_path)
    connect.assert_not_called()
    assert external.read_bytes() == b"synthetic"


def test_database_replacement_detected_before_initialization(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from integracao_bd_dominio import incidents

    initialize_history(tmp_path)
    db = tmp_path / "incidents.sqlite3"
    other = tmp_path / "replacement"
    other.write_bytes(b"synthetic")
    other.chmod(0o600)
    connection = Mock()

    def swap(*args, **kwargs):
        other.replace(db)
        return connection

    monkeypatch.setattr(incidents.sqlite3, "connect", swap)
    with pytest.raises(ValueError, match="substituído"):
        list_pending_incidents(tmp_path)
    connection.execute.assert_not_called()
    connection.close.assert_called_once()


def _receiver(tmp_path, monkeypatch):
    """Inbox e controle separados, como exige a custódia por tentativa."""
    inbox, control = tmp_path / "inbox", tmp_path / "control"
    inbox.mkdir(mode=0o700)
    control.mkdir(mode=0o700)
    monkeypatch.setenv("IBD_RECEIVER_STATE_DIR", str(control))
    initialize_history(control)
    return inbox, control


def _legacy_rejection(inbox, control, *, mtime=None):
    """Intenção de quarentena gravada por receptor anterior ao protocolo de tentativas.

    Desde a R2.3.4 a raiz do inbox não gera novas intenções; as já gravadas
    continuam sendo recuperadas por ``_recover_quarantines`` a cada ciclo.
    """
    from integracao_bd_dominio import incidents, sync

    source = inbox / f"{uuid4()}.snapshot.json"
    source.write_bytes(b"synthetic invalid")
    source.chmod(0o600)
    if mtime is not None:
        os.utime(source, (mtime, mtime))
    info = incidents._entry(source)
    incidents.record_incident(
        control,
        event_type="rejected",
        file_name=source.name,
        reason_code="invalid_snapshot",
        entry_identity=sync._entry_identity(source, info),
        rename_identity=sync._rename_identity(info),
    )
    return source


# A fronteira "intention" (falha ao gravar a intenção a partir da raiz) foi
# aposentada: o receptor atual não cria intenções para entradas na raiz.
@pytest.mark.parametrize("boundary", ["before_move", "after_move"])
def test_receiver_recovers_after_history_failure(tmp_path, monkeypatch, boundary):
    import sqlite3

    from integracao_bd_dominio import incidents, sync

    inbox, control = _receiver(tmp_path, monkeypatch)
    source = _legacy_rejection(inbox, control)
    db = tmp_path / "panel.sqlite3"
    owner, method = {
        "before_move": (sync, "_quarantine"),
        "after_move": (incidents, "confirm_quarantine"),
    }[boundary]

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("synthetic")

    with monkeypatch.context() as patch:
        patch.setattr(owner, method, fail)
        with pytest.raises(sqlite3.OperationalError):
            sync.import_inbox(inbox, db)
    assert source.exists() == (boundary != "after_move")
    assert not db.exists()
    prior = incidents.pending_quarantines(control)
    assert len(prior) == 1
    assert sync.import_inbox(inbox, db) == 0
    assert sync.import_inbox(inbox, db) == 0
    [row] = list_pending_incidents(control)
    assert row["quarantine_status"] == "confirmed"
    assert row["resolution_status"] == "pending"
    assert row["event_id"] == prior[0]["event_id"]
    assert (control / ".quarantine" / row["destination"]).is_file()
    assert not source.exists()


@pytest.mark.parametrize(
    "scenario", ["missing", "unexpected", "both", "swap_during_move"]
)
def test_receiver_keeps_ambiguous_intention_pending(tmp_path, monkeypatch, scenario):
    import os
    from datetime import UTC, datetime, timedelta

    from integracao_bd_dominio import incidents, maintenance, sync

    inbox, control = _receiver(tmp_path, monkeypatch)
    source = _legacy_rejection(inbox, control)
    db = tmp_path / "panel.sqlite3"
    real_replace = os.replace

    def interrupt(move_from, move_to):
        if move_from == source:
            if scenario == "missing":
                source.unlink()
                return
            if scenario == "unexpected":
                source.unlink()
            if scenario in {"both", "unexpected"}:
                move_to.write_bytes(b"different")
                return
            replacement = tmp_path / "replacement"
            replacement.write_bytes(b"different")
            real_replace(replacement, source)
        real_replace(move_from, move_to)

    with monkeypatch.context() as patch:
        patch.setattr(sync.os, "replace", interrupt)
        assert sync.import_inbox(inbox, db) == 0
    assert sync.import_inbox(inbox, db) == 0
    [row] = incidents.pending_quarantines(control)
    assert row["quarantine_status"] == "pending"
    assert not db.exists()
    if scenario == "both":
        target = control / ".quarantine" / row["destination"]
        backups = tmp_path / "backups"
        backups.mkdir(mode=0o700)
        older = (datetime.now(UTC) - timedelta(days=60)).timestamp()
        for entry in (source, target):
            entry.chmod(0o600)
            os.utime(entry, (older, older))
        latest = inbox / f"{uuid4()}.snapshot.json"
        latest.write_bytes(b"synthetic")
        latest.chmod(0o600)
        counts = maintenance.prune_files(inbox, db, backups)
        assert counts["snapshots"] == counts["quarantine"] == 0
        assert source.exists() and target.exists()


@pytest.mark.skipif(
    os.name != "nt",
    reason="Custódia POSIX exige modo compartilhado com identidade SFTP separada (root/Docker)",
)
def test_nonregular_incident_is_deduplicated_and_never_read(tmp_path, monkeypatch):
    # Protocolo atual: a entrada não regular está dentro de uma tentativa concluída.
    from integracao_bd_dominio import sync

    inbox, control = _receiver(tmp_path, monkeypatch)
    folder = inbox / ("attempt-" + uuid4().hex)
    folder.mkdir(mode=0o700)
    entry = folder / f"{uuid4()}.snapshot.json"
    entry.mkdir()
    (folder / f"{entry.name}.manifest.json").write_bytes(b"{}")
    (folder / "ready").write_bytes(b"{}")
    original_open = sync.os.open

    def guard(path, *args, **kwargs):
        assert Path(path) != entry
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(sync.os, "open", guard)
    for _ in range(2):
        assert sync.import_inbox(inbox, tmp_path / "panel.sqlite3") == 0
    [record] = (control / "custody").iterdir()
    assert sorted(child.name for child in record.iterdir()) == ["rejected.json"]
    assert json.loads((record / "rejected.json").read_text())["reason"] == "unsafe_entry"
    assert entry.is_dir()


def test_operational_open_does_not_initialize(tmp_path):
    from integracao_bd_dominio import incidents, maintenance, sync

    state = tmp_path / "inbox"
    backups = tmp_path / "backups"
    state.mkdir(mode=0o700)
    backups.mkdir(mode=0o700)
    db = tmp_path / "panel.sqlite3"
    for action in (
        lambda: incidents.list_pending_incidents(state),
        lambda: incidents.pending_quarantines(state),
        lambda: sync.import_inbox(state, db),
        lambda: maintenance.prune_files(state, db, backups),
        lambda: record_incident(
            state,
            file_name=f"{uuid4()}.snapshot.json",
            event_type="inspection_required",
            reason_code="unsafe_entry",
        ),
    ):
        with pytest.raises(ValueError, match="Banco de incidentes ausente"):
            action()
    assert not list(state.iterdir())
    assert not db.exists()
    identity = initialize_history(state)
    assert incidents.pending_quarantines(state) == []
    assert (state / "incidents.initialized").read_text().find(identity) >= 0
    assert not (state / "incidents.sqlite3-journal").exists()
    with pytest.raises(ValueError, match="já tem artefatos"):
        initialize_history(state)


def test_interrupted_initialization_requires_explicit_resume(tmp_path, monkeypatch):
    import json
    import sqlite3
    from contextlib import closing

    from integracao_bd_dominio import incidents

    def interrupted(*args):
        raise OSError("synthetic marker publication failure")

    with monkeypatch.context() as patch:
        patch.setattr(incidents, "_publish_marker", interrupted)
        with pytest.raises(OSError):
            initialize_history(tmp_path)
    db = tmp_path / "incidents.sqlite3"
    assert db.is_file()
    assert not (tmp_path / "incidents.initialized").exists()
    with pytest.raises(ValueError, match="Metadados"):
        list_pending_incidents(tmp_path)
    with pytest.raises(ValueError, match="Esquema legado"):
        adopt_history(tmp_path, offline_confirmed=True)
    with closing(sqlite3.connect(db)) as connection:
        identity = connection.execute(
            "SELECT history_id FROM incident_history_meta"
        ).fetchone()[0]
    with pytest.raises(ValueError, match="diverge"):
        adopt_history(tmp_path, offline_confirmed=True, resume_identity=str(uuid4()))
    adopt_history(tmp_path, offline_confirmed=True, resume_identity=identity)
    assert (
        json.loads((tmp_path / "incidents.initialized").read_text())["history_id"]
        == identity
    )
    assert list_pending_incidents(tmp_path) == []


def test_adopts_version_one_without_changing_pending_plan(tmp_path):
    import sqlite3
    from contextlib import closing

    from integracao_bd_dominio import incidents

    initialize_history(tmp_path)
    record_incident(
        tmp_path,
        file_name=f"{uuid4()}.snapshot.json",
        event_type="rejected",
        reason_code="invalid_snapshot",
        entry_identity="synthetic-entry",
        rename_identity="synthetic-destination",
    )
    expected = incidents.pending_quarantines(tmp_path)
    (tmp_path / "incidents.initialized").unlink()
    with (
        closing(sqlite3.connect(tmp_path / "incidents.sqlite3")) as connection,
        connection,
    ):
        connection.execute("DROP TABLE incident_history_meta")
        connection.execute("PRAGMA user_version = 1")
    adopt_history(tmp_path, offline_confirmed=True)
    assert incidents.pending_quarantines(tmp_path) == expected


@pytest.mark.parametrize("stage", ["before", "after"])
@pytest.mark.parametrize(
    "loss", ["database", "marker", "both", "other", "empty", "corrupt"]
)
def test_lost_history_blocks_recovery_redelivery_and_retention(
    tmp_path, monkeypatch, stage, loss
):
    from datetime import UTC, datetime, timedelta

    from integracao_bd_dominio import incidents, maintenance, sync
    from integracao_bd_dominio.extractor import write_snapshot
    from integracao_bd_dominio.snapshots import import_snapshot, load_snapshot

    inbox, control = _receiver(tmp_path, monkeypatch)
    backups = tmp_path / "backups"
    backups.mkdir(mode=0o700)
    db = tmp_path / "panel.sqlite3"
    snapshot = {
        "snapshot_id": str(uuid4()),
        "version": 1,
        "generated_at": (datetime.now(UTC) - timedelta(days=1)).isoformat(),
        "companies": [{"codi_emp": 1, "nome_emp": "Sintetica"}],
        "employees": [],
        "vacations": [],
        "certificates": [],
    }
    import_snapshot(db, snapshot)
    source = _legacy_rejection(inbox, control, mtime=1)

    def interrupt(*args, **kwargs):
        raise OSError("synthetic interruption")

    with monkeypatch.context() as patch:
        if stage == "before":
            patch.setattr(sync, "_quarantine", interrupt)
        else:
            patch.setattr(incidents, "confirm_quarantine", interrupt)
        with pytest.raises(OSError, match="interruption"):
            sync.import_inbox(inbox, db)
    [pending] = incidents.pending_quarantines(control)
    destination = control / ".quarantine" / pending["destination"]
    assert destination.exists() == (stage == "after")
    # Reentrega pelo protocolo atual: tentativa nova e completa.
    redelivery = {
        **snapshot,
        "snapshot_id": str(uuid4()),
        "generated_at": datetime.now(UTC).isoformat(),
    }
    folder = inbox / ("attempt-" + uuid4().hex)
    folder.mkdir(mode=0o700)
    published = write_snapshot(redelivery, folder)
    manifest = sync._local_pair(published, redelivery["snapshot_id"], create=True)
    (folder / "ready").write_bytes(manifest.read_bytes())
    history = control / "incidents.sqlite3"
    marker = control / "incidents.initialized"
    if loss in {"database", "both"}:
        history.unlink()
    if loss in {"marker", "both"}:
        marker.unlink()
    if loss == "other":
        other = tmp_path / "other"
        other.mkdir(mode=0o700)
        initialize_history(other)
        (other / history.name).replace(history)
    if loss in {"empty", "corrupt"}:
        history.write_bytes(b"" if loss == "empty" else b"synthetic corruption")
    watched = (history, marker, source, destination, published, manifest, folder / "ready")
    bytes_before = {
        path: path.read_bytes() if path.exists() else None for path in watched
    }
    for action in (
        lambda: sync.import_inbox(inbox, db),
        lambda: maintenance.prune_files(inbox, db, backups),
    ):
        import sqlite3

        with pytest.raises((ValueError, sqlite3.DatabaseError)):
            action()
        assert {
            path: path.read_bytes() if path.exists() else None for path in watched
        } == bytes_before
        assert load_snapshot(db)["snapshot_id"] == snapshot["snapshot_id"]
        assert not (control / "custody").exists()


def test_provision_rejects_orphan_journal_and_prior_receiver_evidence(tmp_path):
    journal = tmp_path / "incidents.sqlite3-journal"
    journal.write_bytes(b"synthetic")
    journal.chmod(0o600)
    with pytest.raises(ValueError, match="sem banco"):
        initialize_history(tmp_path)
    assert journal.read_bytes() == b"synthetic"
    journal.unlink()
    (tmp_path / ".quarantine").mkdir()
    with pytest.raises(ValueError, match="vestígios"):
        initialize_history(tmp_path)
    assert not (tmp_path / "incidents.sqlite3").exists()
