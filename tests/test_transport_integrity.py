import json
import re
import sqlite3
import os
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from integracao_bd_dominio import sync
from integracao_bd_dominio.extractor import write_snapshot
from integracao_bd_dominio.incidents import initialize_history
from integracao_bd_dominio.snapshots import load_snapshot
from integracao_bd_dominio.snapshots import import_snapshot


@pytest.fixture
def simulated_protocol_only(monkeypatch):
    # Exercita a montagem de lotes com SFTP simulado, não habilita envio real.
    monkeypatch.setattr(sync, "_require_sftp_custody", lambda: None)


# Em POSIX, a custódia exige identidade SFTP separada (modo compartilhado, que depende
# de chown/root); sem ela o receptor recusa a importação por desenho.
custody_platform = pytest.mark.skipif(
    os.name != "nt",
    reason="Custódia POSIX exige modo compartilhado com identidade SFTP separada (root/Docker)",
)


@pytest.fixture(autouse=True)
def private_control(tmp_path, monkeypatch):
    control = tmp_path / "control"
    control.mkdir(mode=0o700)
    monkeypatch.setenv("IBD_RECEIVER_STATE_DIR", str(control))


def snapshot(version=1):
    return {"snapshot_id": str(uuid4()), "version": version,
            "generated_at": datetime.now(UTC).isoformat(),
            "companies": [{"codi_emp": 1, "nome_emp": "Ficticia"}],
            "employees": [], "vacations": [], "certificates": []}


def pair(folder, value):
    if folder.name == "inbox":
        folder = folder / ("attempt-" + uuid4().hex)
        folder.mkdir(mode=0o700)
    path = write_snapshot(value, folder)
    sync._local_pair(path, value["snapshot_id"], create=True)
    if folder.name.startswith("attempt-"):
        (folder / "ready").write_bytes(sync._manifest_path(path).read_bytes())
        (folder / "ready").chmod(0o600)
    return path


def setup_receiver(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir(mode=0o700)
    initialize_history(Path(os.environ["IBD_RECEIVER_STATE_DIR"]))
    return inbox, tmp_path / "panel.sqlite3"


@custody_platform
@pytest.mark.parametrize("version", [1, 2])
def test_valid_pair_and_legacy_versions(tmp_path, version):
    inbox, db = setup_receiver(tmp_path)
    value = snapshot(version)
    pair(inbox, value)
    assert sync.import_inbox(inbox, db) == 1
    assert load_snapshot(db)["snapshot_id"] == value["snapshot_id"]
    assert sync.import_inbox(inbox, db) == 0


@custody_platform
@pytest.mark.parametrize("change", ["byte", "hash", "missing_hash", "uuid", "version", "name", "malformed", "duplicate", "extra"])
def test_invalid_pair_never_imported(tmp_path, change):
    inbox, db = setup_receiver(tmp_path)
    value = snapshot()
    path = pair(inbox, value)
    manifest = sync._manifest_path(path)
    record = json.loads(manifest.read_bytes())
    if change == "byte":
        path.write_bytes(path.read_bytes() + b" ")
    elif change == "malformed":
        manifest.write_text("{", encoding="utf-8")
    elif change == "duplicate":
        manifest.write_text('{"manifest_version":1,"manifest_version":1}', encoding="utf-8")
    else:
        if change == "hash": record["sha256"] = "0" * 64
        if change == "missing_hash": del record["sha256"]
        if change == "uuid": record["snapshot_id"] = str(uuid4())
        if change == "version": record["snapshot_version"] = 2
        if change == "name": record["filename"] = "../other"
        if change == "extra": record["extra"] = 1
        manifest.write_text(json.dumps(record), encoding="utf-8")
    if change not in {"byte"}:
        (path.parent / "ready").write_bytes(manifest.read_bytes())
    assert sync.import_inbox(inbox, db) == 0
    assert load_snapshot(db) is None


@custody_platform
def test_partial_and_missing_manifest_remain_unimported(tmp_path):
    inbox, db = setup_receiver(tmp_path)
    value = snapshot()
    folder = inbox / ("attempt-" + uuid4().hex)
    folder.mkdir()
    path = write_snapshot(value, folder)
    assert sync.import_inbox(inbox, db) == 0
    assert path.exists()
    sync._local_pair(path, value["snapshot_id"], create=True)
    (folder / "ready").write_bytes(sync._manifest_path(path).read_bytes())
    assert sync.import_inbox(inbox, db) == 1


def test_pending_manifest_cannot_be_regenerated_or_changed(tmp_path):
    value = snapshot()
    path = pair(tmp_path, value)
    with pytest.raises(FileExistsError):
        sync._local_pair(path, value["snapshot_id"], create=True)
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError):
        sync._local_pair(path, value["snapshot_id"])


def test_transport_batch_stops_on_collision_without_overwrite(tmp_path, monkeypatch, simulated_protocol_only):
    value = snapshot()
    path = pair(tmp_path, value)
    key, known = tmp_path / "key", tmp_path / "known"
    key.touch(); known.touch()
    transport = sync.SFTPTransport(host="lab.example", user="ibd", port=22,
                                   key_file=key, known_hosts=known, remote_directory="/inbox")
    execute = MagicMock(return_value=MagicMock(returncode=1))
    monkeypatch.setattr(sync.subprocess, "run", execute)
    with pytest.raises(sync.SFTPTransportError):
        transport.send(path, value["snapshot_id"])
    commands = execute.call_args.kwargs["input"].splitlines()
    assert commands[0].startswith("mkdir ")
    assert commands[0].startswith('mkdir "/inbox/attempt-')
    assert commands[7].startswith("rename ") and commands[7].endswith('/ready"')
    assert not any(line.startswith("ln ") for line in commands)


@custody_platform
def test_invalid_later_pair_preserves_active_data(tmp_path):
    inbox, db = setup_receiver(tmp_path)
    first = snapshot()
    pair(inbox, first)
    assert sync.import_inbox(inbox, db) == 1
    before = load_snapshot(db)
    later = snapshot()
    path = pair(inbox, later)
    path.write_bytes(path.read_bytes() + b" ")
    assert sync.import_inbox(inbox, db) == 0
    after = load_snapshot(db)
    assert (after["snapshot_id"], after["imported_at"]) == (before["snapshot_id"], before["imported_at"])


@custody_platform
def test_same_uuid_different_content_preserves_active_data(tmp_path):
    inbox, db = setup_receiver(tmp_path)
    value = snapshot()
    path = pair(inbox, value)
    assert sync.import_inbox(inbox, db) == 1
    before = load_snapshot(db)
    original = path.read_bytes()
    value["companies"][0]["nome_emp"] = "Outra ficticia"
    # 1) Reescrever a tentativa já custodiada não tem efeito: ela é terminal.
    path.write_text(json.dumps(value), encoding="utf-8")
    sync._manifest_path(path).write_text(json.dumps(sync._manifest(path.read_bytes(), value, path.name)), encoding="utf-8")
    (path.parent / "ready").write_bytes(sync._manifest_path(path).read_bytes())
    assert sync.import_inbox(inbox, db) == 0
    custody = Path(os.environ["IBD_RECEIVER_STATE_DIR"]) / "custody" / path.parent.name / path.name
    assert custody.read_bytes() == original
    # 2) Uma nova tentativa com o mesmo UUID e bytes diferentes é rejeitada.
    pair(inbox, value)
    assert sync.import_inbox(inbox, db) == 0
    status = json.loads((Path(os.environ["IBD_RECEIVER_STATE_DIR"]) / "receiver.status.json").read_text())
    assert status["status"] == "rejected" and status["rejected_files"] == 1
    after = load_snapshot(db)
    assert (after["snapshot_id"], after["imported_at"]) == (before["snapshot_id"], before["imported_at"])


def test_retry_after_failure_preserves_pair(tmp_path, monkeypatch, simulated_protocol_only):
    value = snapshot()
    path = pair(tmp_path, value)
    key, known = tmp_path / "key", tmp_path / "known"
    key.touch(); known.touch()
    transport = sync.SFTPTransport(host="lab.example", user="ibd", port=22,
                                   key_file=key, known_hosts=known, remote_directory="/inbox")
    execute = MagicMock(side_effect=[MagicMock(returncode=1), MagicMock(returncode=0)])
    monkeypatch.setattr(sync.subprocess, "run", execute)
    original = path.read_bytes(), sync._manifest_path(path).read_bytes()
    with pytest.raises(sync.SFTPTransportError):
        transport.send(path, value["snapshot_id"])
    transport.send(path, value["snapshot_id"])
    assert original == (path.read_bytes(), sync._manifest_path(path).read_bytes())
    first, second = [call.kwargs["input"].splitlines()[0] for call in execute.call_args_list]
    assert first != second


@custody_platform
def test_import_failure_preserves_active_data(tmp_path, monkeypatch):
    inbox, db = setup_receiver(tmp_path)
    value = snapshot()
    path = pair(inbox, value)
    assert sync.import_inbox(inbox, db) == 1
    before = load_snapshot(db)
    other = snapshot()
    pair(inbox, other)
    monkeypatch.setattr(sync, "import_snapshot", lambda *_, **__: (_ for _ in ()).throw(RuntimeError("synthetic")))
    with pytest.raises(RuntimeError):
        sync.import_inbox(inbox, db)
    after = load_snapshot(db)
    assert (after["snapshot_id"], after["imported_at"]) == (before["snapshot_id"], before["imported_at"])


def test_verified_uuid_hash_is_transactional_and_persists_after_new_snapshot(tmp_path):
    db = tmp_path / "panel.sqlite3"
    first = snapshot()
    first["generated_at"] = "2025-01-01T00:00:00+00:00"
    second = snapshot()
    second["generated_at"] = "2025-01-02T00:00:00+00:00"
    assert import_snapshot(db, first, verified_sha256="a" * 64)
    assert import_snapshot(db, second, verified_sha256="b" * 64)
    before = load_snapshot(db)
    with pytest.raises(ValueError, match="bytes diferentes"):
        import_snapshot(db, first, verified_sha256="c" * 64)
    after = load_snapshot(db)
    assert (after["snapshot_id"], after["imported_at"]) == (before["snapshot_id"], before["imported_at"])


def test_historical_snapshot_without_hash_is_not_reinterpreted(tmp_path):
    db = tmp_path / "panel.sqlite3"
    first = snapshot()
    assert import_snapshot(db, first)
    before = load_snapshot(db)
    with pytest.raises(ValueError, match="histórico não comprovado"):
        import_snapshot(db, first, verified_sha256="a" * 64)
    assert load_snapshot(db)["imported_at"] == before["imported_at"]


def test_integrity_index_rolls_back_with_failed_import(tmp_path):
    db = tmp_path / "panel.sqlite3"
    first = snapshot()
    first["generated_at"] = "2025-01-01T00:00:00+00:00"
    second = snapshot()
    second["generated_at"] = "2025-01-02T00:00:00+00:00"
    assert import_snapshot(db, first, verified_sha256="a" * 64)
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TRIGGER fail_row BEFORE INSERT ON snapshot_rows BEGIN SELECT RAISE(ABORT, 'synthetic'); END")
    with pytest.raises(sqlite3.IntegrityError):
        import_snapshot(db, second, verified_sha256="b" * 64)
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM snapshot_integrity WHERE snapshot_id = ?", (second["snapshot_id"],)).fetchone()[0] == 0
    assert load_snapshot(db)["snapshot_id"] == first["snapshot_id"]


def synthetic_sftp_on(inbox, fail=None):
    """Executa o lote SFTP do sender sobre um diretório local, sem rede."""
    def run(_command, **kwargs):
        for line in kwargs["input"].splitlines():
            operation = line.split()[0]
            args = re.findall(r'"([^"]*)"', line)
            local = [inbox.joinpath(*arg[len("/inbox/"):].split("/")) for arg in args if arg.startswith("/inbox/")]
            if fail is not None and fail(operation, args):
                return MagicMock(returncode=1)
            if operation == "mkdir":
                try:
                    local[0].mkdir()
                except FileExistsError:
                    return MagicMock(returncode=1)
            elif operation == "put":
                local[0].write_bytes(Path(args[0]).read_bytes())
            elif operation == "chmod":
                local[0].chmod(0o640)
            elif operation == "rename":
                if local[1].exists():
                    return MagicMock(returncode=1)
                local[0].rename(local[1])
            else:
                return MagicMock(returncode=1)  # Nenhum outro comando é esperado.
        return MagicMock(returncode=0)
    return run


def test_existing_remote_attempt_directory_is_never_reused(tmp_path, monkeypatch, simulated_protocol_only):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    value = snapshot()
    out = tmp_path / "out"
    out.mkdir()
    path = pair(out, value)
    key, known = tmp_path / "key", tmp_path / "known"
    key.touch(); known.touch()
    transport = sync.SFTPTransport(host="lab.example", user="ibd", port=22,
                                   key_file=key, known_hosts=known, remote_directory="/inbox")
    fixed = uuid4()
    monkeypatch.setattr(sync, "uuid4", lambda: fixed)
    existing = inbox / ("attempt-" + fixed.hex)
    existing.mkdir()
    (existing / "evidence").write_bytes(b"previous")
    batches = []

    def recording(command, **kwargs):
        batches.append(kwargs["input"].splitlines())
        return synthetic_sftp_on(inbox)(command, **kwargs)

    monkeypatch.setattr(sync.subprocess, "run", recording)
    with pytest.raises(sync.SFTPTransportError):
        transport.send(path, value["snapshot_id"])
    assert os.listdir(existing) == ["evidence"] and (existing / "evidence").read_bytes() == b"previous"
    assert len(batches[0]) == 8 and batches[0][-1].endswith('/ready"')


@custody_platform
def test_partial_remote_publication_is_not_overwritten_on_retry(tmp_path, monkeypatch, simulated_protocol_only):
    inbox, db = setup_receiver(tmp_path)
    value = snapshot()
    out = tmp_path / "out"
    out.mkdir()
    path = pair(out, value)
    key, known = tmp_path / "key", tmp_path / "known"
    key.touch(); known.touch()
    transport = sync.SFTPTransport(host="lab.example", user="ibd", port=22,
                                   key_file=key, known_hosts=known, remote_directory="/inbox")
    # Falha ao publicar o manifesto: a tentativa fica sem manifesto e sem marcador.
    monkeypatch.setattr(sync.subprocess, "run", synthetic_sftp_on(
        inbox, fail=lambda operation, args: operation == "put" and args[1].endswith(".manifest.json")))
    with pytest.raises(sync.SFTPTransportError):
        transport.send(path, value["snapshot_id"])
    [partial] = [entry for entry in inbox.iterdir() if entry.name.startswith("attempt-")]
    before = {entry.name: entry.read_bytes() for entry in partial.iterdir()}
    assert sorted(before) == [path.name]
    assert sync.import_inbox(inbox, db) == 0
    monkeypatch.setattr(sync.subprocess, "run", synthetic_sftp_on(inbox))
    transport.send(path, value["snapshot_id"])
    assert {entry.name: entry.read_bytes() for entry in partial.iterdir()} == before
    assert len([entry for entry in inbox.iterdir() if entry.name.startswith("attempt-")]) == 2
    assert sync.import_inbox(inbox, db) == 1
    assert load_snapshot(db)["snapshot_id"] == value["snapshot_id"]


@custody_platform
def test_orphan_manifest_cannot_be_associated_with_new_publication(tmp_path, monkeypatch, simulated_protocol_only):
    """Substitui o XFAIL do protocolo por hard link: cada tentativa é isolada."""
    inbox, db = setup_receiver(tmp_path)
    value = snapshot()
    out = tmp_path / "out"
    out.mkdir()
    path = pair(out, value)
    orphan_root = inbox / (path.name + ".manifest.json")
    orphan_root.write_bytes(b"orphan at inbox root")
    orphan_attempt = inbox / ("attempt-" + uuid4().hex)
    orphan_attempt.mkdir()
    (orphan_attempt / (path.name + ".manifest.json")).write_bytes(sync._manifest_path(path).read_bytes())
    (orphan_attempt / "ready").write_bytes(sync._manifest_path(path).read_bytes())
    key, known = tmp_path / "key", tmp_path / "known"
    key.touch(); known.touch()
    transport = sync.SFTPTransport(host="lab.example", user="ibd", port=22,
                                   key_file=key, known_hosts=known, remote_directory="/inbox")
    monkeypatch.setattr(sync.subprocess, "run", synthetic_sftp_on(inbox))
    transport.send(path, value["snapshot_id"])
    [new] = [entry for entry in inbox.iterdir() if entry.name.startswith("attempt-") and entry != orphan_attempt]
    assert sorted(entry.name for entry in new.iterdir()) == sorted([path.name, path.name + ".manifest.json", "ready"])
    assert orphan_root.read_bytes() == b"orphan at inbox root"
    assert sorted(entry.name for entry in orphan_attempt.iterdir()) == [path.name + ".manifest.json", "ready"]
    assert sync.import_inbox(inbox, db) == 1
    custody = Path(os.environ["IBD_RECEIVER_STATE_DIR"]) / "custody"
    assert (custody / orphan_attempt.name / "rejected.json").exists()
    assert (custody / new.name / "imported.json").exists()
