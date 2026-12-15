"""Separação entre conta SFTP e importador, com dados exclusivamente sintéticos."""

import errno
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from integracao_bd_dominio import maintenance, sync
from integracao_bd_dominio.incidents import initialize_history
from integracao_bd_dominio.snapshots import import_snapshot, load_snapshot

POSIX = os.name != "nt"
ROOT = POSIX and os.geteuid() == 0
posix_only = pytest.mark.skipif(not POSIX, reason="Permissões POSIX")
root_only = pytest.mark.skipif(not ROOT, reason="chown real exige root (Docker)")

# Em POSIX, a custódia exige identidade SFTP separada (modo compartilhado, que depende
# de chown/root); sem ela o receptor recusa a importação por desenho.
custody_platform = pytest.mark.skipif(
    os.name != "nt",
    reason="Custódia POSIX exige modo compartilhado com identidade SFTP separada (root/Docker)",
)

IDENTITY_VARIABLES = (
    "IBD_INBOX_OWNER_UID",
    "IBD_INBOX_SENDER_UID",
    "IBD_INBOX_SHARED_GID",
    "IBD_RECEIVER_STATE_DIR",
    "IBD_SQLITE_READ_GID",
)


@pytest.fixture(autouse=True)
def clean_identity_environment(monkeypatch):
    for name in IDENTITY_VARIABLES:
        monkeypatch.delenv(name, raising=False)


def sample(*, generated_at=None, company="Empresa Sintética"):
    return {
        "snapshot_id": str(uuid4()),
        "version": 1,
        "generated_at": (generated_at or datetime.now(UTC)).isoformat(),
        "companies": [{"codi_emp": 1, "nome_emp": company}],
        "employees": [],
        "vacations": [],
        "certificates": [],
    }


def private_dir(path):
    path.mkdir(mode=0o700)
    if POSIX:
        path.chmod(0o700)
    return path


def deliver(inbox, data, *, mode=0o600, uid=None, gid=None):
    path = inbox / f"{data['snapshot_id']}.snapshot.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    if uid is not None:
        os.chown(path, uid, gid)
    if POSIX:
        path.chmod(mode)
    return path


def deliver_attempt(inbox, data=None, *, name=None, content=None, manifest=None):
    """Publica como o sender R2.3.5: tentativa própria, par e marcador de conclusão."""
    folder = inbox / ("attempt-" + uuid4().hex)
    folder.mkdir(mode=0o700)
    if data is not None:
        name = f"{data['snapshot_id']}.snapshot.json"
        content = json.dumps(data).encode("utf-8")
        manifest = json.dumps(sync._manifest(content, data, name)).encode("ascii")
    path = folder / name
    path.write_bytes(content)
    (folder / (name + ".manifest.json")).write_bytes(manifest)
    (folder / "ready").write_bytes(manifest)
    if POSIX:
        for entry in folder.iterdir():
            entry.chmod(0o600)
    return path


def age(path, days):
    moment = (datetime.now(UTC) - timedelta(days=days)).timestamp()
    os.utime(path, (moment, moment), follow_symlinks=False)


def legacy_with_state(tmp_path, monkeypatch):
    inbox = private_dir(tmp_path / "inbox")
    state = private_dir(tmp_path / "receiver")
    initialize_history(state)
    monkeypatch.setenv("IBD_RECEIVER_STATE_DIR", str(state))
    return inbox, state, tmp_path / "panel.sqlite3"


POSIX_CUSTODY_PENDING = (
    "Pendência de homologação: custódia POSIX exige modo compartilhado com UID SFTP "
    "separado e chown real (root em laboratório autorizado)"
)


@pytest.fixture
def custody_receiver(request, tmp_path, monkeypatch):
    """Receptor com custódia: local no Windows; compartilhado (root) em POSIX."""
    if os.name == "nt":
        inbox, state, db = legacy_with_state(tmp_path, monkeypatch)
        publish = lambda data=None, **options: deliver_attempt(inbox, data, **options)
        own = lambda path: None
    elif ROOT:
        env = request.getfixturevalue("shared")
        inbox, state, db = env.inbox, env.state, env.db
        publish = env.deliver_attempt
        own = lambda path: os.chown(path, env.sender, env.gid, follow_symlinks=False)
    else:
        pytest.skip(POSIX_CUSTODY_PENDING)

    class Receiver:
        pass

    receiver = Receiver()
    receiver.inbox, receiver.state, receiver.db = inbox, state, db
    receiver.publish, receiver.own = publish, own
    return receiver


def custody_record(state, path):
    folder = state / "custody" / path.parent.name
    return sorted(entry.name for entry in folder.iterdir()), json.loads(
        (folder / "rejected.json").read_text()
    )


# --- Configuração e compatibilidade -------------------------------------------------


def test_default_layout_keeps_controls_in_inbox(tmp_path):
    inbox = private_dir(tmp_path / "inbox")
    initialize_history(inbox)
    layout = sync.receiver_layout(inbox)
    assert layout.control == layout.inbox == inbox.resolve()
    assert not layout.shared
    # Sem diretório de controle separado não há custódia privada: nada é importado.
    path = deliver_attempt(inbox, sample())
    with pytest.raises(ValueError, match="Custódia"):
        sync.import_inbox(inbox, tmp_path / "panel.sqlite3")
    status = json.loads((inbox / "receiver.status.json").read_text())
    assert status["status"] == "failed"
    assert path.exists() and not (inbox / "custody").exists()
    assert load_snapshot(tmp_path / "panel.sqlite3") is None


@custody_platform
def test_state_directory_holds_lock_status_and_quarantine(tmp_path, monkeypatch):
    inbox, state, db = legacy_with_state(tmp_path, monkeypatch)
    good = deliver_attempt(inbox, sample())
    name = f"{uuid4()}.snapshot.json"
    bad = deliver_attempt(inbox, name=name, content="inválido".encode(), manifest=b"{}")
    before = sorted(path.name for path in inbox.iterdir())
    assert sync.import_inbox(inbox, db) == 1
    assert sorted(path.name for path in inbox.iterdir()) == before  # Entrada nunca alterada.
    assert json.loads((state / "receiver.status.json").read_text())["status"] == (
        "imported_with_rejections"
    )
    assert (state / "custody" / good.parent.name / "imported.json").exists()
    assert (state / "custody" / bad.parent.name / "rejected.json").exists()
    assert not (state / ".quarantine").exists()
    assert not (state / ".receiver.lock").exists()


def test_state_directory_lock_blocks_import_restore_and_prune(tmp_path, monkeypatch):
    inbox, state, db = legacy_with_state(tmp_path, monkeypatch)
    backups = private_dir(tmp_path / "backups")
    import_snapshot(db, sample())
    backup = maintenance.backup_sqlite(db, backups)
    with sync.exclusive_run(state, "receiver"):
        with pytest.raises(RuntimeError, match="simultânea"):
            sync.import_inbox(inbox, db)
        with pytest.raises(RuntimeError, match="simultânea"):
            maintenance.prune_files(inbox, db, backups)
        with pytest.raises(RuntimeError, match="simultânea"):
            maintenance.restore_sqlite(
                backup, db, backups, inbox, offline_confirmed=True
            )
    # Um lock no inbox não substitui o lock do diretório de controle configurado.
    assert maintenance.prune_files(inbox, db, backups)["snapshots"] == 0


def test_legacy_lock_left_in_inbox_blocks_migrated_receiver(tmp_path, monkeypatch):
    inbox, _, db = legacy_with_state(tmp_path, monkeypatch)
    (inbox / ".receiver.lock").write_text(
        f"pid={os.getpid()} host={socket.gethostname()} started=x\n"
    )
    with pytest.raises(RuntimeError, match="legado"):
        sync.import_inbox(inbox, db)


@pytest.mark.parametrize(
    "relation", ["same", "inside", "parent", "symlink", "relative"]
)
def test_state_directory_must_be_separate_and_private(tmp_path, monkeypatch, relation):
    inbox = private_dir(tmp_path / "inbox")
    if relation == "same":
        state = inbox
    elif relation == "inside":
        state = private_dir(inbox / "controle")
    elif relation == "parent":
        state = tmp_path
    elif relation == "relative":
        state = Path("receiver")
    else:
        target = private_dir(tmp_path / "real")
        state = tmp_path / "link"
        try:
            state.symlink_to(target, target_is_directory=True)
        except OSError:
            pytest.skip("symlink indisponível neste ambiente")
    monkeypatch.setenv("IBD_RECEIVER_STATE_DIR", str(state))
    with pytest.raises(ValueError):
        sync.receiver_layout(inbox)


@posix_only
def test_state_directory_with_group_access_is_rejected(tmp_path, monkeypatch):
    inbox = private_dir(tmp_path / "inbox")
    state = private_dir(tmp_path / "receiver")
    state.chmod(0o750)
    monkeypatch.setenv("IBD_RECEIVER_STATE_DIR", str(state))
    with pytest.raises(ValueError, match="controle"):
        sync.receiver_layout(inbox)


@pytest.mark.parametrize(
    ("sender", "group"),
    [("10003", None), (None, "10003"), ("abc", "10003"), ("10003", "0"), ("-1", "5")],
)
def test_incomplete_or_invalid_shared_configuration(
    tmp_path, monkeypatch, sender, group
):
    inbox = private_dir(tmp_path / "inbox")
    if sender is not None:
        monkeypatch.setenv("IBD_INBOX_SENDER_UID", sender)
    if group is not None:
        monkeypatch.setenv("IBD_INBOX_SHARED_GID", group)
    with pytest.raises(ValueError):
        sync.receiver_layout(inbox)


@posix_only
def test_shared_mode_requires_state_directory(tmp_path, monkeypatch):
    inbox = private_dir(tmp_path / "inbox")
    monkeypatch.setenv("IBD_INBOX_SENDER_UID", "10003")
    monkeypatch.setenv("IBD_INBOX_SHARED_GID", "10003")
    with pytest.raises(ValueError, match="IBD_RECEIVER_STATE_DIR"):
        sync.receiver_layout(inbox)


# --- Leitura segura e entradas hostis -----------------------------------------------


@custody_platform
def test_directory_entry_is_reported_without_aborting_import(tmp_path, monkeypatch):
    inbox, state, db = legacy_with_state(tmp_path, monkeypatch)
    holder = deliver_attempt(inbox, sample())
    odd = holder.parent / holder.name
    odd.unlink()
    odd.mkdir()  # Entrada não regular no lugar do snapshot da tentativa.
    deliver_attempt(inbox, sample())
    assert sync.import_inbox(inbox, db) == 1
    assert odd.is_dir()  # Não é movida nem apagada automaticamente.
    status = json.loads((state / "receiver.status.json").read_text())
    assert status["status"] == "imported_with_rejections"
    assert status["inspection_required"] == 1
    assert status["rejected_files"] == 0


@posix_only
def test_fifo_entry_does_not_block_receiver(custody_receiver):
    receiver = custody_receiver
    path = receiver.publish(sample())
    path.unlink()
    os.mkfifo(path, 0o640)
    receiver.own(path)
    assert sync.import_inbox(receiver.inbox, receiver.db) == 0
    assert stat.S_ISFIFO(path.lstat().st_mode)  # Nunca aberta, movida ou apagada.
    names, record = custody_record(receiver.state, path)
    assert names == ["rejected.json"] and record["reason"] == "unsafe_entry"
    status = json.loads((receiver.state / "receiver.status.json").read_text())
    assert status["inspection_required"] == 1


def test_symlink_is_quarantined_without_reading_target(custody_receiver, tmp_path):
    receiver = custody_receiver
    outside = tmp_path / "fora.json"
    secret = sample(company="Alvo Externo")
    outside.write_text(json.dumps(secret))
    path = receiver.publish(secret)
    path.unlink()
    try:
        path.symlink_to(outside)
    except OSError:
        pytest.skip("symlink indisponível neste ambiente")
    receiver.own(path)
    assert sync.import_inbox(receiver.inbox, receiver.db) == 0
    assert load_snapshot(receiver.db) is None
    assert outside.read_text() == json.dumps(secret)
    assert path.is_symlink()  # A entrada do remetente é preservada.
    names, record = custody_record(receiver.state, path)
    assert names == ["rejected.json"] and record["reason"] == "invalid_attempt"


@posix_only
def test_hard_linked_snapshot_is_quarantined(custody_receiver, tmp_path):
    # No Windows o número de links não é verificado; exigência apenas POSIX.
    receiver = custody_receiver
    path = receiver.publish(sample())
    os.link(path, tmp_path / "outra-referencia")
    assert sync.import_inbox(receiver.inbox, receiver.db) == 0
    assert load_snapshot(receiver.db) is None
    assert (tmp_path / "outra-referencia").exists() and path.exists()
    names, record = custody_record(receiver.state, path)
    assert names == ["rejected.json"] and record["reason"] == "invalid_attempt"


@custody_platform
def test_content_change_during_read_is_rejected(tmp_path, monkeypatch):
    inbox, state, db = legacy_with_state(tmp_path, monkeypatch)
    previous = sample(generated_at=datetime.now(UTC) - timedelta(days=1))
    import_snapshot(db, previous)
    path = deliver_attempt(inbox, sample())
    real_read = os.read
    changed = []

    def concurrent_writer(descriptor, size):
        chunk = real_read(descriptor, size)
        if not changed:
            changed.append(True)
            with path.open("ab") as stream:  # O remetente ainda é dono do arquivo.
                stream.write(b" ")
        return chunk

    monkeypatch.setattr(os, "read", concurrent_writer)
    assert sync.import_inbox(inbox, db) == 0
    monkeypatch.setattr(os, "read", real_read)
    assert changed
    assert load_snapshot(db)["snapshot_id"] == previous["snapshot_id"]
    # Rejeitada antes da cópia: nenhum byte instável entra na custódia.
    custody = state / "custody" / path.parent.name
    assert sorted(entry.name for entry in custody.iterdir()) == ["rejected.json"]


@custody_platform
def test_replacement_between_check_and_open_is_rejected(tmp_path, monkeypatch):
    inbox, state, db = legacy_with_state(tmp_path, monkeypatch)
    path = deliver_attempt(inbox, sample())
    impostor = sample(company="Substituto")
    staged = tmp_path / "staged.json"
    staged.write_text(json.dumps({**impostor, "snapshot_id": path.name[:36]}))
    if POSIX:
        staged.chmod(0o600)
    real_open = os.open

    def swap_then_open(target, flags, *args, **kwargs):
        if flags == sync._READ_FLAGS and Path(target) == path and staged.exists():
            os.replace(staged, path)
        return real_open(target, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", swap_then_open)
    assert sync.import_inbox(inbox, db) == 0
    monkeypatch.setattr(os, "open", real_open)
    assert load_snapshot(db) is None
    assert path.is_file()  # A entrada do remetente nunca é movida nem apagada.
    assert not (state / ".quarantine").exists()
    assert json.loads((state / "receiver.status.json").read_text())["rejected_files"] == 1
    assert (state / "custody" / path.parent.name / "rejected.json").exists()


@custody_platform
def test_rejected_replacement_is_not_reprocessed_later(tmp_path, monkeypatch):
    inbox, state, db = legacy_with_state(tmp_path, monkeypatch)
    path = deliver_attempt(inbox, sample())
    staged = tmp_path / "invalid.json"
    staged.write_bytes(b"synthetic invalid")
    if POSIX:
        staged.chmod(0o600)
    real_open = os.open

    def swap_then_open(target, flags, *args, **kwargs):
        if flags == sync._READ_FLAGS and Path(target) == path and staged.exists():
            os.replace(staged, path)
        return real_open(target, flags, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", swap_then_open)
        assert sync.import_inbox(inbox, db) == 0
    assert path.exists()
    assert sync.import_inbox(inbox, db) == 0
    status = json.loads((state / "receiver.status.json").read_text())
    assert status["status"] == "unchanged" and status["rejected_files"] == 0
    assert path.read_bytes() == b"synthetic invalid"  # Preservada para inspeção.


@posix_only
def test_symlink_swapped_after_check_is_not_followed(custody_receiver, tmp_path, monkeypatch):
    receiver = custody_receiver
    path = receiver.publish(sample())
    outside = tmp_path / "fora.json"
    target = sample(company="Alvo Externo")
    outside.write_text(json.dumps({**target, "snapshot_id": path.name[:36]}))
    outside.chmod(0o600)
    real_open = os.open

    def swap_then_open(name, flags, *args, **kwargs):
        # Em POSIX a leitura usa dir_fd e nome relativo dentro da tentativa.
        if flags == sync._READ_FLAGS and Path(name).name == path.name and not path.is_symlink():
            path.unlink()
            path.symlink_to(outside)
            receiver.own(path)
        return real_open(name, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", swap_then_open)
    assert sync.import_inbox(receiver.inbox, receiver.db) == 0
    monkeypatch.setattr(os, "open", real_open)
    assert load_snapshot(receiver.db) is None
    assert outside.exists()
    assert path.is_symlink()
    names, record = custody_record(receiver.state, path)
    assert names == ["rejected.json"] and record["reason"] == "invalid_attempt"


@custody_platform
def test_cross_mount_quarantine_fails_safely(tmp_path, monkeypatch):
    # No protocolo por tentativa, a publicação na custódia substitui a quarentena.
    inbox, state, db = legacy_with_state(tmp_path, monkeypatch)
    previous = sample(generated_at=datetime.now(UTC) - timedelta(days=1))
    import_snapshot(db, previous)
    path = deliver_attempt(inbox, sample())
    real_rename = os.rename

    def cross_device(source, destination, *args, **kwargs):
        if Path(destination).parent == state / "custody":
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real_rename(source, destination, *args, **kwargs)

    monkeypatch.setattr(os, "rename", cross_device)
    with pytest.raises(OSError):
        sync.import_inbox(inbox, db)
    monkeypatch.setattr(os, "rename", real_rename)
    assert path.exists()
    assert list((state / "custody").iterdir()) == []  # Sem cópia parcial publicada.
    assert load_snapshot(db)["snapshot_id"] == previous["snapshot_id"]
    assert json.loads((state / "receiver.status.json").read_text())["status"] == (
        "failed"
    )


@posix_only
def test_quarantine_retention_handles_links_and_bad_modes(tmp_path, monkeypatch):
    inbox, state, db = legacy_with_state(tmp_path, monkeypatch)
    backups = private_dir(tmp_path / "backups")
    import_snapshot(db, sample())
    quarantine = private_dir(state / ".quarantine")
    outside = tmp_path / "preservar.txt"
    outside.write_text("fora")
    link = quarantine / f"{uuid4()}.snapshot.json.{uuid4().hex}.invalid"
    link.symlink_to(outside)
    loose = quarantine / f"{uuid4()}.snapshot.json.{uuid4().hex}.invalid"
    loose.write_text("sintético")
    loose.chmod(0o644)
    for path in (link, loose):
        age(path, 60)
    assert maintenance.prune_files(inbox, db, backups)["quarantine"] == 2
    assert outside.read_text() == "fora"


# --- Modo compartilhado com UIDs reais (root em contêiner) ---------------------------


def _existing_ids():
    import grp
    import pwd

    sender = next(
        entry.pw_uid for entry in pwd.getpwall() if entry.pw_uid not in (0, os.getuid())
    )
    groups = [
        entry.gr_gid
        for entry in grp.getgrall()
        if entry.gr_gid not in (0, os.getegid())
    ]
    return sender, groups[0], groups[1]


@pytest.fixture
def shared(tmp_path, monkeypatch):
    if not ROOT:
        pytest.skip("chown real exige root (Docker)")
    sender, gid, other_gid = _existing_ids()
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    os.chown(inbox, os.getuid(), gid)
    inbox.chmod(0o3770)
    state = private_dir(tmp_path / "receiver")
    real_groups = os.getgroups()
    monkeypatch.setattr(os, "getgroups", lambda: [*real_groups, gid])
    monkeypatch.setenv("IBD_INBOX_SENDER_UID", str(sender))
    monkeypatch.setenv("IBD_INBOX_SHARED_GID", str(gid))
    initialize_history(state)
    monkeypatch.setenv("IBD_RECEIVER_STATE_DIR", str(state))

    class Shared:
        pass

    env = Shared()
    env.inbox, env.state, env.db = inbox, state, tmp_path / "panel.sqlite3"
    env.sender, env.gid, env.other_gid = sender, gid, other_gid
    env.deliver = lambda data, mode=0o640, uid=sender, group=gid: deliver(
        inbox, data, mode=mode, uid=uid, gid=group
    )

    def deliver_shared_attempt(data=None, *, mode=0o640, uid=sender, group=gid, **options):
        path = deliver_attempt(inbox, data, **options)
        for entry in path.parent.iterdir():
            os.chown(entry, uid, group)
            entry.chmod(mode)
        os.chown(path.parent, sender, gid)
        path.parent.chmod(0o750)
        return path

    env.deliver_attempt = deliver_shared_attempt
    return env


@root_only
def test_shared_inbox_imports_sender_files_without_inbox_controls(shared):
    data = sample()
    path = shared.deliver_attempt(data)
    layout = sync.receiver_layout(shared.inbox)
    assert layout.shared and layout.file_uid == shared.sender
    assert sync.import_inbox(shared.inbox, shared.db) == 1
    assert load_snapshot(shared.db)["snapshot_id"] == data["snapshot_id"]
    # Nenhum controle do receptor na inbox; a tentativa permanece intacta.
    assert [entry.name for entry in shared.inbox.iterdir()] == [path.parent.name]
    assert (shared.state / "custody" / path.parent.name / "imported.json").exists()
    assert (shared.state / "receiver.status.json").exists()


@root_only
@pytest.mark.parametrize(
    ("mode", "owner", "group"),
    [
        (0o600, "sender", "shared"),  # Sem leitura pelo grupo importador.
        (0o660, "sender", "shared"),  # Escrita de grupo.
        (0o644, "sender", "shared"),  # Leitura por outros.
        (0o740, "sender", "shared"),  # Executável.
        (0o2640, "sender", "shared"),  # Bit especial.
        (0o640, "importer", "shared"),  # Dono incorreto.
        (0o640, "sender", "other"),  # Grupo incorreto.
    ],
)
def test_shared_inbox_rejects_unauthorized_file_metadata(shared, mode, owner, group):
    uid = shared.sender if owner == "sender" else os.getuid()
    gid = shared.gid if group == "shared" else shared.other_gid
    path = shared.deliver_attempt(sample(), mode=mode, uid=uid, group=gid)
    assert sync.import_inbox(shared.inbox, shared.db) == 0
    assert path.exists()  # A entrada SFTP nunca é movida nem apagada.
    assert load_snapshot(shared.db) is None
    names, record = custody_record(shared.state, path)
    assert names == ["rejected.json"] and record["reason"] == "invalid_attempt"


@root_only
@pytest.mark.parametrize("mode", [0o3770, 0o3730])
def test_shared_inbox_accepts_restricted_modes(shared, mode):
    shared.inbox.chmod(mode)
    assert sync.receiver_layout(shared.inbox).shared


@root_only
@pytest.mark.parametrize(
    "mode", [0o770, 0o2770, 0o1770, 0o3775, 0o3771, 0o3700, 0o3750, 0o7770]
)
def test_shared_inbox_rejects_excessive_or_unsafe_modes(shared, mode):
    shared.inbox.chmod(mode)
    with pytest.raises(ValueError, match="inbox compartilhado"):
        sync.receiver_layout(shared.inbox)


@root_only
def test_shared_inbox_rejects_wrong_owner_or_group(shared):
    os.chown(shared.inbox, os.getuid(), shared.other_gid)
    shared.inbox.chmod(0o3770)
    with pytest.raises(ValueError, match="inbox compartilhado"):
        sync.receiver_layout(shared.inbox)
    os.chown(shared.inbox, shared.sender, shared.gid)
    shared.inbox.chmod(0o3770)
    with pytest.raises(ValueError, match="inbox compartilhado"):
        sync.receiver_layout(shared.inbox)


@root_only
@pytest.mark.parametrize(
    "case",
    ["same_uid", "missing_uid", "missing_gid", "primary", "not_member", "sqlite"],
)
def test_shared_identities_are_validated(shared, monkeypatch, case):
    if case == "same_uid":
        monkeypatch.setattr(os, "getuid", lambda: shared.sender)
    elif case == "missing_uid":
        monkeypatch.setenv("IBD_INBOX_SENDER_UID", "3999999998")
    elif case == "missing_gid":
        monkeypatch.setenv("IBD_INBOX_SHARED_GID", "3999999998")
    elif case == "primary":
        monkeypatch.setattr(os, "getegid", lambda: shared.gid)
    elif case == "not_member":
        monkeypatch.setattr(os, "getgroups", list)
    else:
        monkeypatch.setenv("IBD_SQLITE_READ_GID", str(shared.gid))
    with pytest.raises(ValueError):
        sync.receiver_layout(shared.inbox)


@root_only
def test_shared_inbox_rejects_owner_override_for_other_uid(shared, monkeypatch):
    monkeypatch.setenv("IBD_INBOX_OWNER_UID", str(shared.sender))
    with pytest.raises(ValueError, match="importador"):
        sync.receiver_layout(shared.inbox)


@root_only
def test_sender_cannot_block_receiver_with_fake_controls(shared):
    lock = shared.inbox / ".receiver.lock"
    lock.write_text(f"pid={os.getpid()} host={socket.gethostname()} started=x\n")
    os.chown(lock, shared.sender, shared.gid)
    fake_quarantine = shared.inbox / ".quarantine"
    fake_quarantine.mkdir()
    os.chown(fake_quarantine, shared.sender, shared.gid)
    fake_status = shared.inbox / "receiver.status.json"
    fake_status.write_text('{"status": "imported"}')
    os.chown(fake_status, shared.sender, shared.gid)
    shared.deliver(sample())
    assert sync.import_inbox(shared.inbox, shared.db) == 1
    assert fake_status.read_text() == '{"status": "imported"}'
    assert (
        json.loads((shared.state / "receiver.status.json").read_text())["status"]
        == "imported"
    )


@root_only
def test_shared_retention_removes_only_authorized_snapshots(shared):
    backups = private_dir(shared.db.parent / "backups")
    current = sample(generated_at=datetime.now(UTC) - timedelta(days=2))
    protected = shared.deliver(current)
    assert sync.import_inbox(shared.inbox, shared.db) == 1
    old = shared.deliver(sample(generated_at=datetime.now(UTC) - timedelta(days=3)))
    newest = shared.deliver(sample(generated_at=datetime.now(UTC) - timedelta(days=4)))
    unrelated = shared.inbox / "outro.txt"
    unrelated.write_text("preservar")
    for path in (protected, old):
        age(path, 60)
    quarantined = private_dir(shared.state / ".quarantine") / (
        f"{uuid4()}.snapshot.json.{uuid4().hex}.invalid"
    )
    quarantined.write_text("sintético")
    os.chown(quarantined, shared.sender, shared.gid)
    age(quarantined, 60)
    counts = maintenance.prune_files(shared.inbox, shared.db, backups)
    assert counts["snapshots"] == 1 and counts["quarantine"] == 1
    assert not old.exists() and not quarantined.exists()
    assert protected.exists() and newest.exists() and unrelated.exists()


@root_only
def test_shared_retention_refuses_unexpected_owner_before_deleting(shared):
    backups = private_dir(shared.db.parent / "backups")
    old = shared.deliver(sample())
    age(old, 60)
    foreign = shared.deliver(sample(), uid=os.getuid())
    with pytest.raises(ValueError):
        maintenance.prune_files(shared.inbox, shared.db, backups)
    assert old.exists() and foreign.exists()


# --- Retenção diante de entradas criadas pelo remetente (11.8-D) ---------------------


def _sender_entry(shared, kind, outside):
    """Entrada anômala com nome de snapshot, criável apenas pela conta SFTP."""
    path = shared.inbox / f"{uuid4()}.snapshot.json"
    if kind == "directory":
        path.mkdir()
        os.chown(path, shared.sender, shared.gid)
    elif kind == "symlink":
        path.symlink_to(outside)
        os.lchown(path, shared.sender, shared.gid)
    elif kind == "hardlink":
        path = shared.deliver(sample())
        os.link(path, shared.inbox / "outra-referencia")
    else:  # Modo permissivo.
        path = shared.deliver(sample(), mode=0o666)
    return path


@root_only
@pytest.mark.parametrize("kind", ["directory", "symlink", "hardlink", "mode"])
def test_sender_anomaly_does_not_block_shared_retention(shared, tmp_path, kind):
    backups = private_dir(tmp_path / "backups")
    outside = tmp_path / "fora.txt"
    outside.write_text("preservar")
    import_snapshot(shared.db, sample())  # Snapshot protegido ausente do inbox.
    older = shared.deliver(sample())
    newest_valid = shared.deliver(sample())
    age(older, 60)
    age(newest_valid, 50)
    anomaly = _sender_entry(shared, kind, outside)
    counts = maintenance.prune_files(shared.inbox, shared.db, backups)
    # O mais recente é calculado só entre válidos: a anomalia recente não
    # desprotege o arquivo válido mais novo.
    assert counts["snapshots"] == 1 and counts["inspection"] == 1
    assert not older.exists() and newest_valid.exists()
    assert os.path.lexists(anomaly)
    assert outside.read_text() == "preservar"


@root_only
def test_sender_directory_in_quarantine_is_preserved(shared, tmp_path):
    backups = private_dir(tmp_path / "backups")
    import_snapshot(shared.db, sample())
    quarantine = private_dir(shared.state / ".quarantine")
    swapped = quarantine / f"{uuid4()}.snapshot.json.{uuid4().hex}.invalid"
    swapped.mkdir()
    os.chown(swapped, shared.sender, shared.gid)
    expired = quarantine / f"{uuid4()}.snapshot.json.{uuid4().hex}.invalid"
    expired.write_text("sintético")
    os.chown(expired, shared.sender, shared.gid)
    for path in (swapped, expired):
        age(path, 60)
    counts = maintenance.prune_files(shared.inbox, shared.db, backups)
    assert counts["quarantine"] == 1 and counts["inspection"] == 1
    assert swapped.is_dir() and not expired.exists()


@root_only
def test_quarantine_swap_race_no_longer_blocks_retention(shared, tmp_path, monkeypatch):
    """Cenário B da 11.8-C, reproduzido de ponta a ponta."""
    backups = private_dir(tmp_path / "backups")
    import_snapshot(shared.db, sample())
    bad = shared.inbox / f"{uuid4()}.snapshot.json"
    bad.write_text("inválido")
    os.chown(bad, shared.sender, shared.gid)
    bad.chmod(0o640)
    real_replace = os.replace

    def swap(source, destination, *args, **kwargs):
        if Path(source) == bad:
            bad.unlink()
            bad.mkdir()
            os.chown(bad, shared.sender, shared.gid)
        return real_replace(source, destination, *args, **kwargs)

    monkeypatch.setattr(os, "replace", swap)
    sync.import_inbox(shared.inbox, shared.db)
    monkeypatch.setattr(os, "replace", real_replace)
    moved = list((shared.state / ".quarantine").iterdir())
    assert [path.is_dir() for path in moved] == [True]
    age(moved[0], 60)
    counts = maintenance.prune_files(shared.inbox, shared.db, backups)
    assert counts["inspection"] == 1 and moved[0].is_dir()


@root_only
def test_foreign_directory_in_shared_inbox_stays_fail_closed(shared, tmp_path):
    backups = private_dir(tmp_path / "backups")
    old = shared.deliver(sample())
    age(old, 60)
    foreign = shared.inbox / f"{uuid4()}.snapshot.json"
    foreign.mkdir()  # Dono = importador: não é algo que o remetente consiga criar.
    with pytest.raises(sync.NonRegularEntry):
        maintenance.prune_files(shared.inbox, shared.db, backups)
    assert old.exists() and foreign.is_dir()


@root_only
def test_foreign_owner_in_quarantine_stays_fail_closed(shared, tmp_path):
    backups = private_dir(tmp_path / "backups")
    quarantine = private_dir(shared.state / ".quarantine")
    stranger = quarantine / f"{uuid4()}.snapshot.json.{uuid4().hex}.invalid"
    stranger.mkdir()
    os.chown(stranger, shared.sender + 1, shared.gid)
    with pytest.raises(ValueError, match="Proprietário"):
        maintenance.prune_files(shared.inbox, shared.db, backups)
    assert stranger.is_dir()


@root_only
@pytest.mark.parametrize("operation", ["lstat", "unlink"])
def test_unexpected_filesystem_errors_stay_fail_closed(
    shared, tmp_path, monkeypatch, operation
):
    backups = private_dir(tmp_path / "backups")
    old = shared.deliver(sample())
    keep = shared.deliver(sample())
    age(old, 60)
    real = getattr(Path, operation)

    def denied(self, *args, **kwargs):
        if self == old:
            raise PermissionError(errno.EACCES, "negado")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, operation, denied)
    with pytest.raises(PermissionError):
        maintenance.prune_files(shared.inbox, shared.db, backups)
    monkeypatch.setattr(Path, operation, real)
    assert old.exists() and keep.exists()


@root_only
def test_sender_swap_after_selection_is_preserved(shared, tmp_path, monkeypatch):
    backups = private_dir(tmp_path / "backups")
    old = shared.deliver(sample())
    shared.deliver(sample())
    age(old, 60)
    replacement = tmp_path / "substituto"
    replacement.write_text("conteúdo novo do remetente")
    os.chown(replacement, shared.sender, shared.gid)
    replacement.chmod(0o640)
    real_entry = maintenance._shared_snapshot_entry

    def swap_after_check(path, layout):
        info = real_entry(path, layout)
        if path == old:
            os.replace(replacement, old)  # Mesmo nome, outro inode.
        return info

    monkeypatch.setattr(maintenance, "_shared_snapshot_entry", swap_after_check)
    counts = maintenance.prune_files(shared.inbox, shared.db, backups)
    assert counts["snapshots"] == 0 and counts["inspection"] == 1
    assert old.read_text() == "conteúdo novo do remetente"


@posix_only
def test_legacy_directory_in_inbox_stays_fail_closed(tmp_path, monkeypatch):
    inbox, _, db = legacy_with_state(tmp_path, monkeypatch)
    backups = private_dir(tmp_path / "backups")
    import_snapshot(db, sample())
    old = deliver(inbox, sample())
    age(old, 60)
    (inbox / f"{uuid4()}.snapshot.json").mkdir()
    with pytest.raises(ValueError, match="não regular"):
        maintenance.prune_files(inbox, db, backups)
    assert old.exists()


def test_legacy_directory_in_quarantine_is_preserved(tmp_path, monkeypatch):
    inbox, state, db = legacy_with_state(tmp_path, monkeypatch)
    backups = private_dir(tmp_path / "backups")
    import_snapshot(db, sample())
    odd = private_dir(state / ".quarantine") / (
        f"{uuid4()}.snapshot.json.{uuid4().hex}.invalid"
    )
    odd.mkdir()
    counts = maintenance.prune_files(inbox, db, backups)
    assert counts["inspection"] == 1 and odd.is_dir()


@root_only
def test_shared_restore_uses_state_directory_lock(shared):
    backups = private_dir(shared.db.parent / "backups")
    data = sample()
    import_snapshot(shared.db, data)
    backup = maintenance.backup_sqlite(shared.db, backups)
    with (
        sync.exclusive_run(shared.state, "receiver"),
        pytest.raises(RuntimeError, match="simultânea"),
    ):
        maintenance.restore_sqlite(
            backup, shared.db, backups, shared.inbox, offline_confirmed=True
        )
    maintenance.restore_sqlite(
        backup, shared.db, backups, shared.inbox, offline_confirmed=True
    )
    assert load_snapshot(shared.db)["snapshot_id"] == data["snapshot_id"]


# --- Isolamento real entre processos (contas ibd-* criadas no contêiner) -------------


def _accounts():
    import grp
    import pwd

    try:
        return {
            name: pwd.getpwnam(name) for name in ("ibd-web", "ibd-import", "ibd-sftp")
        }, grp.getgrnam("ibd-sftp").gr_gid
    except KeyError:
        return None, None


ATTEMPTS = r"""
import json, os, sys
results = {}
def attempt(name, action):
    try:
        action()
        results[name] = "allowed"
    except PermissionError:
        results[name] = "denied"
for name, code in json.loads(sys.argv[1]).items():
    attempt(name, lambda code=code: exec(code))
print(json.dumps(results))
"""


@pytest.mark.skipif(not ROOT, reason="Troca de identidade exige root (Docker)")
def test_kernel_isolation_between_sftp_importer_and_panel():
    users, sftp_gid = _accounts()
    if users is None:
        pytest.skip("Contas ibd-web, ibd-import e ibd-sftp não provisionadas")
    web, importer, sender = users["ibd-web"], users["ibd-import"], users["ibd-sftp"]
    base = Path(tempfile.mkdtemp(prefix="ibd-identities-", dir="/tmp"))
    try:
        base.chmod(0o755)
        chroot = base / "sftp"
        chroot.mkdir(mode=0o755)
        inbox = chroot / "inbox"
        inbox.mkdir()
        os.chown(inbox, importer.pw_uid, sftp_gid)
        inbox.chmod(0o3770)
        dirs = {}
        for name in ("receiver", "lib", "backups"):
            dirs[name] = base / name
            dirs[name].mkdir(mode=0o700)
            os.chown(dirs[name], importer.pw_uid, importer.pw_gid)
        os.chown(dirs["lib"], importer.pw_uid, web.pw_gid)
        dirs["lib"].chmod(0o710)
        for ancestor in dirs["receiver"].parents:
            info = ancestor.stat()
            assert info.st_uid in {0, importer.pw_uid}
            assert not info.st_mode & 0o022 or info.st_mode & stat.S_ISVTX
        assert stat.S_IMODE(dirs["receiver"].stat().st_mode) == 0o700
        db = dirs["lib"] / "panel.sqlite3"
        env = {
            "PATH": os.environ.get("PATH", ""),
            "IBD_INBOX_SENDER_UID": str(sender.pw_uid),
            "IBD_INBOX_SHARED_GID": str(sftp_gid),
            "IBD_RECEIVER_STATE_DIR": str(dirs["receiver"]),
            "IBD_SQLITE_READ_GID": str(web.pw_gid),
        }

        def run(user, args, *, check=True, extra_env=None):
            result = subprocess.run(
                [sys.executable, *args],
                user=user.pw_uid,
                group=user.pw_gid,
                extra_groups=[g for g in os.getgrouplist(user.pw_name, user.pw_gid)],
                env={**env, **(extra_env or {})},
                cwd=base,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if check:
                assert result.returncode == 0, result.stderr
            return result

        def attempts(user, actions):
            output = run(user, ["-c", ATTEMPTS, json.dumps(actions)]).stdout
            return json.loads(output)

        def upload(data, name=None):
            final = inbox / (name or f"{data['snapshot_id']}.snapshot.json")
            code = (
                "import os, sys\n"
                "os.umask(0o027)\n"
                "part = sys.argv[1] + '.part'\n"
                "fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)\n"
                "os.write(fd, sys.argv[2].encode()); os.close(fd)\n"
                "os.replace(part, sys.argv[1])\n"
            )
            run(sender, ["-c", code, str(final), json.dumps(data)])
            return final

        def importer_cli(*args):
            return run(importer, ["-B", "-m", *args], check=False)

        result = importer_cli(
            "integracao_bd_dominio.maintenance", "init-incidents", "--inbox", str(inbox)
        )
        assert result.returncode == 0, result.stderr

        first = sample(generated_at=datetime.now(UTC) - timedelta(days=2))
        delivered = upload(first)
        info = delivered.stat()
        assert (info.st_uid, info.st_gid) == (sender.pw_uid, sftp_gid)
        assert stat.S_IMODE(info.st_mode) == 0o640  # umask 0027 + setgid do inbox
        result = importer_cli(
            "integracao_bd_dominio.sync", "--inbox", str(inbox), "--database", str(db)
        )
        assert result.returncode == 0 and "importados: 1" in result.stdout
        assert sorted(p.name for p in inbox.iterdir()) == [delivered.name]

        probe = inbox / "importer-probe"
        run(importer, ["-c", f"open({str(probe)!r}, 'w').close()"])
        receiver = dirs["receiver"]
        sftp_results = attempts(
            sender,
            {
                "listar_controle": f"os.listdir({str(receiver)!r})",
                "criar_no_controle": f"open({str(receiver / 'x')!r}, 'w')",
                "ler_status": f"open({str(receiver / 'receiver.status.json')!r})",
                "apagar_status": f"os.unlink({str(receiver / 'receiver.status.json')!r})",
                "ler_sqlite": f"open({str(db)!r}, 'rb')",
                "listar_backups": f"os.listdir({str(dirs['backups'])!r})",
                "apagar_arquivo_do_importador": f"os.unlink({str(probe)!r})",
                "sobrescrever_arquivo_do_importador": (
                    f"open({str(inbox / 'tmp')!r}, 'w').close(); "
                    f"os.replace({str(inbox / 'tmp')!r}, {str(probe)!r})"
                ),
                "chmod_inbox": f"os.chmod({str(inbox)!r}, 0o777)",
                "criar_no_chroot": f"open({str(chroot / 'x')!r}, 'w')",
                "lock_falso_no_inbox": (
                    f"open({str(inbox / '.receiver.lock')!r}, 'w').write("
                    f"'pid=1 host={socket.gethostname()} started=x\\n')"
                ),
                "quarentena_falsa_no_inbox": f"os.mkdir({str(inbox / '.quarantine')!r})",
            },
        )
        assert sftp_results == {
            "listar_controle": "denied",
            "criar_no_controle": "denied",
            "ler_status": "denied",
            "apagar_status": "denied",
            "ler_sqlite": "denied",
            "listar_backups": "denied",
            "apagar_arquivo_do_importador": "denied",
            "sobrescrever_arquivo_do_importador": "denied",
            "chmod_inbox": "denied",
            "criar_no_chroot": "denied",
            "lock_falso_no_inbox": "allowed",
            "quarentena_falsa_no_inbox": "allowed",
        }
        assert probe.exists()

        web_results = attempts(
            web,
            {
                "listar_inbox": f"os.listdir({str(inbox)!r})",
                "ler_snapshot": f"open({str(delivered)!r}, 'rb')",
                "criar_no_inbox": f"open({str(inbox / 'web')!r}, 'w')",
                "listar_controle": f"os.listdir({str(receiver)!r})",
            },
        )
        assert set(web_results.values()) == {"denied"}

        # Controles falsos no inbox não bloqueiam o receptor; link é quarentenado.
        newer = sample()
        upload(newer)
        hostile = upload(sample(), name=f"{uuid4()}.snapshot.json")
        run(sender, ["-c", f"import os; os.unlink({str(hostile)!r})"])
        run(
            sender,
            ["-c", f"import os; os.symlink({str(db)!r}, {str(hostile)!r})"],
        )
        result = importer_cli(
            "integracao_bd_dominio.sync", "--inbox", str(inbox), "--database", str(db)
        )
        assert result.returncode == 0 and "importados: 1" in result.stdout
        status = json.loads((receiver / "receiver.status.json").read_text())
        assert status["status"] == "imported_with_rejections"
        assert status["snapshot_id"] == newer["snapshot_id"]
        assert not hostile.is_symlink()
        assert any(p.is_symlink() for p in (receiver / ".quarantine").iterdir())
        history = receiver / "incidents.sqlite3"
        marker = receiver / "incidents.initialized"
        assert (history.stat().st_uid, stat.S_IMODE(history.stat().st_mode)) == (
            importer.pw_uid,
            0o600,
        )
        assert (marker.stat().st_uid, stat.S_IMODE(marker.stat().st_mode)) == (
            importer.pw_uid,
            0o600,
        )
        run(
            importer,
            [
                "-B",
                "-c",
                (
                    "import sys; from integracao_bd_dominio.incidents import list_pending_incidents; "
                    "[row] = list_pending_incidents(sys.argv[1]); "
                    "assert row['quarantine_status'] == 'confirmed'; "
                    "assert row['resolution_status'] == 'pending'; "
                    "assert row['file_name'] == sys.argv[2]"
                ),
                str(receiver),
                hostile.name,
            ],
        )
        for user in (sender, web):
            assert attempts(
                user,
                {
                    "ler_historico": f"open({str(history)!r}, 'rb')",
                    "escrever_historico": f"os.open({str(history)!r}, os.O_RDWR)",
                    "ler_marcador": f"open({str(marker)!r}, 'rb')",
                    "escrever_marcador": f"os.open({str(marker)!r}, os.O_RDWR)",
                },
            ) == {
                "ler_historico": "denied",
                "escrever_historico": "denied",
                "ler_marcador": "denied",
                "escrever_marcador": "denied",
            }
        run(
            web,
            [
                "-B",
                "-c",
                (
                    "import sys; from integracao_bd_dominio.snapshots import load_snapshot; "
                    "assert load_snapshot(sys.argv[1])['snapshot_id'] == sys.argv[2]"
                ),
                str(db),
                newer["snapshot_id"],
            ],
        )
        assert attempts(
            web, {"escrever_painel": f"os.open({str(db)!r}, os.O_RDWR)"}
        ) == {"escrever_painel": "denied"}

        # Retenção: o remetente envelhece o próprio arquivo; o importador o remove.
        old_time = (datetime.now(UTC) - timedelta(days=60)).timestamp()
        run(
            sender,
            [
                "-c",
                f"import os; os.utime({str(delivered)!r}, ({old_time}, {old_time}))",
            ],
        )
        run(importer, ["-c", f"import os; os.unlink({str(probe)!r})"])
        result = importer_cli(
            "integracao_bd_dominio.maintenance",
            "prune",
            "--inbox",
            str(inbox),
            "--database",
            str(db),
            "--backup-dir",
            str(dirs["backups"]),
        )
        assert result.returncode == 0, result.stderr
        assert "snapshots=1" in result.stdout
        assert not delivered.exists()
        assert (inbox / f"{newer['snapshot_id']}.snapshot.json").exists()
    finally:
        shutil.rmtree(base, ignore_errors=True)
