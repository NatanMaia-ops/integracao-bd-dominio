import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from integracao_bd_dominio import sync
from integracao_bd_dominio.extractor import write_snapshot
from integracao_bd_dominio.incidents import initialize_history
from integracao_bd_dominio.snapshots import import_snapshot, load_snapshot

# Em POSIX, a custódia exige identidade SFTP separada (modo compartilhado, que
# depende de chown/root). Sem ela o receptor recusa a importação por desenho.
pytestmark = pytest.mark.skipif(
    os.name != "nt",
    reason="Custódia POSIX exige modo compartilhado com identidade SFTP separada (root/Docker)",
)


@pytest.fixture
def receiver(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    control = tmp_path / "control"
    inbox.mkdir(mode=0o700)
    control.mkdir(mode=0o700)
    monkeypatch.setenv("IBD_RECEIVER_STATE_DIR", str(control))
    initialize_history(control)
    return inbox, tmp_path / "panel.sqlite3"


def value(version=1):
    return {"snapshot_id": str(uuid4()), "version": version,
            "generated_at": datetime.now(UTC).isoformat(),
            "companies": [{"codi_emp": 1, "nome_emp": "Empresa ficticia"}],
            "employees": [], "vacations": [], "certificates": []}


def attempt(inbox, snapshot, *, ready=True):
    folder = inbox / ("attempt-" + uuid4().hex)
    folder.mkdir(mode=0o700)
    path = write_snapshot(snapshot, folder)
    manifest = sync._local_pair(path, snapshot["snapshot_id"], create=True)
    if ready:
        (folder / "ready").write_bytes(manifest.read_bytes())
        (folder / "ready").chmod(0o600)
    return path


@pytest.mark.parametrize("version", [1, 2])
def test_attempt_import_and_retry(receiver, version):
    inbox, db = receiver
    data = value(version)
    first = attempt(inbox, data)
    assert sync.import_inbox(inbox, db) == 1
    second_folder = inbox / ("attempt-" + uuid4().hex)
    second_folder.mkdir()
    second = second_folder / first.name
    second.write_bytes(first.read_bytes())
    sync._manifest_path(second).write_bytes(sync._manifest_path(first).read_bytes())
    (second_folder / "ready").write_bytes(sync._manifest_path(first).read_bytes())
    assert sync.import_inbox(inbox, db) == 0
    assert load_snapshot(db)["snapshot_id"] == data["snapshot_id"]


@pytest.mark.parametrize("failure", ["no_marker", "no_snapshot", "no_manifest", "modified", "marker_mismatch"])
def test_partial_and_invalid_attempts_never_import(receiver, failure):
    inbox, db = receiver
    data = value()
    path = attempt(inbox, data, ready=failure != "no_marker")
    if failure == "no_snapshot": path.unlink()
    if failure == "no_manifest": sync._manifest_path(path).unlink()
    if failure == "modified": path.write_bytes(path.read_bytes() + b" ")
    if failure == "marker_mismatch": (path.parent / "ready").write_bytes(b"bad")
    assert sync.import_inbox(inbox, db) == 0
    assert load_snapshot(db) is None
    assert path.parent.exists()


def test_orphans_in_separate_attempts_cannot_be_combined(receiver):
    inbox, db = receiver
    data = value()
    first = attempt(inbox, data)
    second = attempt(inbox, data)
    sync._manifest_path(first).unlink()
    second.unlink()
    assert sync.import_inbox(inbox, db) == 0
    assert load_snapshot(db) is None


# ---- R2.3.5: SFTP sintético que executa o lote do sender sobre um diretório local ----

class FilesystemSftp:
    """Interpreta o lote gerado pelo sender em disco local; nenhuma rede é usada."""

    def __init__(self, inbox, fail=None, exit_after=None):
        self.inbox, self.fail, self.exit_after = inbox, fail, exit_after
        self.batches = []

    def local(self, remote):
        assert remote.startswith("/inbox/")
        path = self.inbox.joinpath(*remote[len("/inbox/"):].split("/"))
        assert self.inbox in path.parents
        return path

    def __call__(self, _command, **kwargs):
        lines = kwargs["input"].splitlines()
        self.batches.append(lines)
        for line in lines:
            operation = line.split()[0]
            args = re.findall(r'"([^"]*)"', line)
            if self.fail is not None and self.fail(operation, args):
                return MagicMock(returncode=1)
            if operation == "mkdir":
                try:
                    self.local(args[0]).mkdir()
                except FileExistsError:
                    return MagicMock(returncode=1)  # Diretório existente nunca é reutilizado.
            elif operation == "put":
                self.local(args[1]).write_bytes(Path(args[0]).read_bytes())
            elif operation == "chmod":
                self.local(args[0]).chmod(0o640)
            elif operation == "rename":
                source, target = self.local(args[0]), self.local(args[1])
                if target.exists():
                    return MagicMock(returncode=1)
                source.rename(target)
            else:
                return MagicMock(returncode=1)
        return MagicMock(returncode=self.exit_after or 0)


def sender_pair(tmp_path, data):
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    path = write_snapshot(data, out)
    sync._local_pair(path, data["snapshot_id"], create=True)
    key, known = tmp_path / "key", tmp_path / "known"
    key.touch(); known.touch()
    transport = sync.SFTPTransport(host="lab.example", user="ibd", port=22,
                                   key_file=key, known_hosts=known, remote_directory="/inbox")
    return path, transport


def attempts(inbox):
    return sorted(path for path in inbox.iterdir() if path.name.startswith("attempt-"))


STATE_FILES = {f"{state}.json" for state in ("validated", "imported", "duplicate", "superseded", "rejected")}


def custody_states(tmp_path):
    root = tmp_path / "control" / "custody"
    return {entry.name: sorted(name for name in os.listdir(entry) if name in STATE_FILES)
            for entry in root.iterdir() if not entry.name.startswith(".")} if root.exists() else {}


def test_end_to_end_publication_is_imported_once_from_custody(receiver, tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "_require_sftp_custody", lambda: None)  # SFTP simulado abaixo.
    inbox, db = receiver
    data = value()
    path, transport = sender_pair(tmp_path, data)
    sftp = FilesystemSftp(inbox)
    monkeypatch.setattr(sync.subprocess, "run", sftp)
    transport.send(path, data["snapshot_id"])
    published = attempts(inbox)
    assert len(published) == 1
    assert sorted(os.listdir(published[0])) == sorted([path.name, path.name + ".manifest.json", "ready"])
    assert sync.import_inbox(inbox, db) == 1
    states = custody_states(tmp_path)
    assert states == {published[0].name: ["imported.json", "validated.json"]}
    custody_copy = tmp_path / "control" / "custody" / published[0].name / path.name
    assert custody_copy.read_bytes() == path.read_bytes()
    assert sync.import_inbox(inbox, db) == 0
    assert custody_states(tmp_path) == states


def test_failure_before_marker_keeps_attempt_pending_and_retry_is_isolated(receiver, tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "_require_sftp_custody", lambda: None)  # SFTP simulado abaixo.
    inbox, db = receiver
    data = value()
    path, transport = sender_pair(tmp_path, data)
    failing = FilesystemSftp(inbox, fail=lambda operation, _args: operation == "rename")
    monkeypatch.setattr(sync.subprocess, "run", failing)
    with pytest.raises(sync.SFTPTransportError):
        transport.send(path, data["snapshot_id"])
    [first] = attempts(inbox)
    assert "ready" not in os.listdir(first) and "ready.part" in os.listdir(first)
    snapshot_before = (first / path.name).read_bytes()
    assert sync.import_inbox(inbox, db) == 0  # Temporário e ausência de marcador: pendente.
    assert custody_states(tmp_path) == {}
    monkeypatch.setattr(sync.subprocess, "run", FilesystemSftp(inbox))
    transport.send(path, data["snapshot_id"])
    second = next(entry for entry in attempts(inbox) if entry != first)
    assert (first / path.name).read_bytes() == snapshot_before
    assert "ready" not in os.listdir(first)
    assert sync.import_inbox(inbox, db) == 1
    assert load_snapshot(db)["snapshot_id"] == data["snapshot_id"]
    assert list(custody_states(tmp_path)) == [second.name]


def test_failure_after_marker_before_local_confirmation_is_idempotent(receiver, tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "_require_sftp_custody", lambda: None)  # SFTP simulado abaixo.
    inbox, db = receiver
    data = value()
    path, transport = sender_pair(tmp_path, data)
    monkeypatch.setattr(sync.subprocess, "run", FilesystemSftp(inbox, exit_after=1))
    with pytest.raises(sync.SFTPTransportError):
        transport.send(path, data["snapshot_id"])  # Publicado, mas o sender não confirmou.
    monkeypatch.setattr(sync.subprocess, "run", FilesystemSftp(inbox))
    transport.send(path, data["snapshot_id"])
    first, second = attempts(inbox)
    assert first != second
    assert sync.import_inbox(inbox, db) == 1
    assert sorted(state for states in custody_states(tmp_path).values() for state in states if state != "validated.json") == ["duplicate.json", "imported.json"]


def test_import_uses_custody_bytes_not_later_inbox_changes(receiver, tmp_path, monkeypatch):
    inbox, db = receiver
    data = value()
    path = attempt(inbox, data)
    original = path.read_bytes()
    real_take = sync._take_custody

    def take_then_tamper(layout, custody, entry):
        outcome = real_take(layout, custody, entry)
        changed = json.loads(original)
        changed["companies"][0]["nome_emp"] = "Alterada depois da custodia"
        path.write_text(json.dumps(changed), encoding="utf-8")
        return outcome

    monkeypatch.setattr(sync, "_take_custody", take_then_tamper)
    assert sync.import_inbox(inbox, db) == 1
    assert load_snapshot(db)["companies"][0]["nome_emp"] == "Empresa ficticia"
    custody = tmp_path / "control" / "custody" / path.parent.name / path.name
    assert custody.read_bytes() == original


def test_restart_after_custody_before_import_uses_custody(receiver, tmp_path, monkeypatch):
    inbox, db = receiver
    data = value()
    path = attempt(inbox, data)
    with monkeypatch.context() as patch:
        patch.setattr(sync, "import_snapshot", lambda *_, **__: (_ for _ in ()).throw(RuntimeError("synthetic")))
        with pytest.raises(RuntimeError):
            sync.import_inbox(inbox, db)
    assert custody_states(tmp_path) == {path.parent.name: ["validated.json"]}
    for child in path.parent.iterdir():
        child.write_bytes(b"replaced after custody")  # A entrada deixa de ser confiável.
    assert sync.import_inbox(inbox, db) == 1
    assert load_snapshot(db)["snapshot_id"] == data["snapshot_id"]


def test_restart_after_commit_before_custody_record_does_not_reimport(receiver, tmp_path, monkeypatch):
    inbox, db = receiver
    data = value()
    attempt(inbox, data)
    real_record = sync._custody_record

    def fail_on_imported(target, state, **fields):
        if state == "imported":
            raise OSError("synthetic failure after commit")
        real_record(target, state, **fields)

    with monkeypatch.context() as patch:
        patch.setattr(sync, "_custody_record", fail_on_imported)
        with pytest.raises(OSError):
            sync.import_inbox(inbox, db)
    committed = load_snapshot(db)
    assert committed["snapshot_id"] == data["snapshot_id"]
    assert sync.import_inbox(inbox, db) == 0
    assert load_snapshot(db)["imported_at"] == committed["imported_at"]
    assert [states for states in custody_states(tmp_path).values()] == [["duplicate.json", "validated.json"]]


def test_two_attempts_with_same_snapshot_in_one_cycle(receiver, tmp_path):
    inbox, db = receiver
    data = value()
    first = attempt(inbox, data)
    second_folder = inbox / ("attempt-" + uuid4().hex)
    second_folder.mkdir()
    for entry in first.parent.iterdir():
        (second_folder / entry.name).write_bytes(entry.read_bytes())
    assert sync.import_inbox(inbox, db) == 1
    outcomes = sorted(state for states in custody_states(tmp_path).values() for state in states if state != "validated.json")
    assert outcomes == ["duplicate.json", "imported.json"]


def test_concurrent_importer_is_blocked_without_touching_custody(receiver, tmp_path):
    inbox, db = receiver
    attempt(inbox, value())
    with sync.exclusive_run(tmp_path / "control", "receiver"), pytest.raises(RuntimeError, match="simultânea"):
        sync.import_inbox(inbox, db)
    assert custody_states(tmp_path) == {}
    assert load_snapshot(db) is None


def test_existing_custody_entry_is_never_overwritten(receiver, tmp_path):
    inbox, _ = receiver
    path = attempt(inbox, value())
    layout = sync.receiver_layout(inbox)
    custody = sync._custody_root(layout)
    target = custody / path.parent.name
    target.mkdir()
    (target / "other-importer").write_bytes(b"kept")
    assert sync._take_custody(layout, custody, path.parent) is None
    assert os.listdir(target) == ["other-importer"]
    assert [name for name in os.listdir(custody) if name.startswith(".incoming-")] == []


def test_rejected_attempt_is_recorded_once_and_left_intact(receiver, tmp_path):
    inbox, db = receiver
    path = attempt(inbox, value())
    path.write_bytes(path.read_bytes() + b" ")
    assert sync.import_inbox(inbox, db) == 0
    control = tmp_path / "control"
    assert json.loads((control / "receiver.status.json").read_text())["rejected_files"] == 1
    assert custody_states(tmp_path) == {path.parent.name: ["rejected.json"]}
    # Os bytes rejeitados ficam custodiados como evidência, nunca importados.
    assert (control / "custody" / path.parent.name / path.name).read_bytes() == path.read_bytes()
    assert sync.import_inbox(inbox, db) == 0
    status = json.loads((control / "receiver.status.json").read_text())
    assert status["status"] == "unchanged" and status["rejected_files"] == 0
    assert path.exists()


def test_new_attempt_with_same_uuid_and_other_bytes_is_rejected(receiver, tmp_path):
    inbox, db = receiver
    data = value()
    attempt(inbox, data)
    assert sync.import_inbox(inbox, db) == 1
    before = load_snapshot(db)
    changed = dict(data, companies=[{"codi_emp": 1, "nome_emp": "Outra ficticia"}])
    attempt(inbox, changed)
    assert sync.import_inbox(inbox, db) == 0
    after = load_snapshot(db)
    assert (after["snapshot_id"], after["imported_at"], after["companies"]) == (
        before["snapshot_id"], before["imported_at"], before["companies"])
    rejected = [entry for entry in (tmp_path / "control" / "custody").iterdir() if (entry / "rejected.json").exists()]
    assert len(rejected) == 1
    assert json.loads((rejected[0] / "rejected.json").read_text())["reason"] == "uuid_hash_conflict"


def test_historical_snapshot_without_hash_is_not_reinterpreted_by_receiver(receiver, tmp_path):
    inbox, db = receiver
    data = value()
    import_snapshot(db, data)  # Importação histórica sem hash verificado.
    before = load_snapshot(db)
    attempt(inbox, data)
    assert sync.import_inbox(inbox, db) == 0
    assert load_snapshot(db)["imported_at"] == before["imported_at"]
    [record] = [json.loads((entry / "rejected.json").read_text()) for entry in (tmp_path / "control" / "custody").iterdir()]
    assert record["reason"] == "unproven_history_hash"


def test_environment_failure_during_import_is_operational_and_retried(receiver, tmp_path, monkeypatch):
    from integracao_bd_dominio import snapshots

    inbox, db = receiver
    first = value()
    attempt(inbox, first)
    assert sync.import_inbox(inbox, db) == 1
    before = load_snapshot(db)
    newer = value()
    path = attempt(inbox, newer)
    original = snapshots.apply_sqlite_permissions

    def broken(*args, **kwargs):
        raise ValueError("Permissões do SQLite inválidas")

    monkeypatch.setattr(snapshots, "apply_sqlite_permissions", broken)
    with pytest.raises(ValueError, match="Permissões do SQLite") as error:
        sync.import_inbox(inbox, db)
    assert not isinstance(error.value, snapshots.SnapshotRejected)
    after = load_snapshot(db)
    assert (after["snapshot_id"], after["imported_at"]) == (before["snapshot_id"], before["imported_at"])
    assert after["local_import_failure_at"] is not None
    custody = tmp_path / "control" / "custody" / path.parent.name
    assert not any((custody / f"{state}.json").exists() for state in sync._TERMINAL_STATES)
    status = json.loads((tmp_path / "control" / "receiver.status.json").read_text())
    assert status["status"] == "failed"
    monkeypatch.setattr(snapshots, "apply_sqlite_permissions", original)
    assert sync.import_inbox(inbox, db) == 1
    assert load_snapshot(db)["snapshot_id"] == newer["snapshot_id"]
    assert (custody / "imported.json").exists()


def test_functional_rejection_has_specific_reason_and_is_not_success(receiver, tmp_path):
    inbox, db = receiver
    attempt(inbox, value())
    assert sync.import_inbox(inbox, db) == 1
    before = load_snapshot(db)
    empty = dict(value(), companies=[])
    path = attempt(inbox, empty)
    assert sync.import_inbox(inbox, db) == 0
    record = json.loads((tmp_path / "control" / "custody" / path.parent.name / "rejected.json").read_text())
    assert record["reason"] == "empty_replacement_unauthorized"
    after = load_snapshot(db)
    assert (after["snapshot_id"], after["imported_at"]) == (before["snapshot_id"], before["imported_at"])
    assert after["local_import_failure_at"] is not None
    status = json.loads((tmp_path / "control" / "receiver.status.json").read_text())
    assert status["status"] == "rejected" and status["rejected_files"] == 1
    assert sync.import_inbox(inbox, db) == 0  # Estado terminal: não reprocessa.


def test_company_scope_is_replaced_not_merged(receiver):
    inbox, db = receiver
    older = value()
    older["generated_at"] = "2025-01-01T00:00:00+00:00"
    newer = value()
    newer["generated_at"] = "2025-01-02T00:00:00+00:00"
    newer["companies"] = [{"codi_emp": 2, "nome_emp": "Outra empresa ficticia"}]
    attempt(inbox, older)
    assert sync.import_inbox(inbox, db) == 1
    attempt(inbox, newer)
    assert sync.import_inbox(inbox, db) == 1
    assert [row["codi_emp"] for row in load_snapshot(db)["companies"]] == [2]


def test_unsafe_attempt_entries_are_reported_without_aborting(receiver, tmp_path):
    inbox, db = receiver
    (inbox / ("attempt-" + uuid4().hex)).write_bytes(b"not a directory")
    (inbox / "attempt-NOT-HEX").mkdir()
    attempt(inbox, value())
    assert sync.import_inbox(inbox, db) == 1
    status = json.loads((tmp_path / "control" / "receiver.status.json").read_text())
    assert status["status"] == "imported_with_rejections" and status["inspection_required"] == 2
