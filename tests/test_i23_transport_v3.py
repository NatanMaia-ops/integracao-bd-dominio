"""Transporte v3 offline, usando o protocolo de tentativas existente."""
import json
import os
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from integracao_bd_dominio import sync
from integracao_bd_dominio.incidents import initialize_history
from integracao_bd_dominio.snapshots import load_snapshot
from test_attempt_delivery import FilesystemSftp
from test_snapshot_v3_contract import v3
from test_extractor import simulated, offline_sender


@pytest.fixture
def receiver(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    control = tmp_path / "control"
    inbox.mkdir(mode=0o700)
    control.mkdir(mode=0o700)
    monkeypatch.setenv("IBD_RECEIVER_STATE_DIR", str(control))
    initialize_history(control)
    if os.name != "nt":
        import grp
        import pwd

        sender_uid = 10003
        shared_gid = 10003
        inbox.chmod(0o3770)
        monkeypatch.setenv("IBD_INBOX_SENDER_UID", str(sender_uid))
        monkeypatch.setenv("IBD_INBOX_SHARED_GID", str(shared_gid))
        if os.geteuid() != 0:
            real_getpwuid = pwd.getpwuid
            real_getgrgid = grp.getgrgid
            real_groups = os.getgroups()
            monkeypatch.setattr(
                pwd,
                "getpwuid",
                lambda uid: SimpleNamespace(pw_uid=sender_uid) if uid == sender_uid else real_getpwuid(uid),
            )
            monkeypatch.setattr(
                grp,
                "getgrgid",
                lambda gid: SimpleNamespace(gr_gid=shared_gid) if gid == shared_gid else real_getgrgid(gid),
            )
            monkeypatch.setattr(os, "getgroups", lambda: [*real_groups, shared_gid])

            resolved_inbox = os.path.abspath(os.fspath(inbox))
            real_path_stat = Path.stat
            real_path_lstat = Path.lstat
            real_os_stat = os.stat
            real_os_lstat = os.lstat
            real_os_fstat = os.fstat

            class _OwnedStat:
                def __init__(self, inner, uid, gid):
                    self._inner = inner
                    self.st_uid = uid
                    self.st_gid = gid

                def __getattr__(self, name):
                    return getattr(self._inner, name)

            def _wrap_stat(path_obj, stat_res):
                try:
                    resolved = os.path.abspath(os.fspath(path_obj))
                except (OSError, TypeError):
                    return stat_res
                if resolved == resolved_inbox:
                    return _OwnedStat(stat_res, os.getuid(), shared_gid)
                if resolved.startswith(resolved_inbox + os.sep):
                    return _OwnedStat(stat_res, sender_uid, shared_gid)
                return stat_res

            monkeypatch.setattr(
                Path,
                "stat",
                lambda self, *a, **kw: _wrap_stat(self, real_path_stat(self, *a, **kw)),
            )
            monkeypatch.setattr(
                Path,
                "lstat",
                lambda self, *a, **kw: _wrap_stat(self, real_path_lstat(self, *a, **kw)),
            )
            monkeypatch.setattr(
                os,
                "stat",
                lambda p, *a, **kw: _OwnedStat(real_os_stat(p, *a, **kw), sender_uid, shared_gid)
                if kw.get("dir_fd") is not None
                else _wrap_stat(p, real_os_stat(p, *a, **kw)),
            )
            monkeypatch.setattr(
                os,
                "lstat",
                lambda p, *a, **kw: _wrap_stat(p, real_os_lstat(p, *a, **kw)),
            )
            def _wrap_fstat(fd):
                res = real_os_fstat(fd)
                try:
                    fd_path = os.readlink(f"/proc/self/fd/{fd}")
                except OSError:
                    return res
                if fd_path == resolved_inbox:
                    return _OwnedStat(res, os.getuid(), shared_gid)
                if fd_path.startswith(resolved_inbox + os.sep):
                    return _OwnedStat(res, sender_uid, shared_gid)
                return res

            monkeypatch.setattr(os, "fstat", _wrap_fstat)
    old_umask = os.umask(0o027) if os.name != "nt" else None
    try:
        yield inbox, tmp_path / "panel.sqlite3"
    finally:
        if old_umask is not None:
            os.umask(old_umask)


@pytest.mark.parametrize('enabled', [False, True])
def test_v3_receiver_requires_opt_in_and_imports(receiver, monkeypatch, enabled):
    inbox, db = receiver
    value = v3.__wrapped__()
    folder = inbox / ('attempt-' + uuid4().hex)
    folder.mkdir()
    payload = json.dumps(value).encode()
    path = folder / (value['snapshot_id'] + '.snapshot.json')
    path.write_bytes(payload)
    manifest = json.dumps(sync._manifest(payload, value, path.name)).encode()
    sync._manifest_path(path).write_bytes(manifest)
    (folder / 'ready').write_bytes(manifest)
    monkeypatch.setenv('IBD_ALLOW_SNAPSHOT_V3', 'yes' if enabled else 'no')
    assert sync.import_inbox(inbox, db) == int(enabled)
    result = load_snapshot(db, allow_v3=True)
    assert (result['fonte_aso'] == value['fonte_aso']) if enabled else result is None


def test_v3_simulated_sender_and_receiver(receiver, tmp_path, monkeypatch):
    from integracao_bd_dominio.extractor import write_snapshot
    inbox, db = receiver
    value = v3.__wrapped__()
    out = tmp_path / 'out'; out.mkdir()
    with pytest.raises(ValueError):
        write_snapshot(value, out)
    path = write_snapshot(value, out, allow_v3=True)
    with pytest.raises(ValueError):
        sync._local_pair(path, value['snapshot_id'], create=True)
    sync._local_pair(path, value['snapshot_id'], create=True, allow_v3=True)
    key, known = tmp_path / 'key', tmp_path / 'known'
    key.touch(); known.touch()
    options = dict(host='lab.example', user='ibd', port=22, key_file=key, known_hosts=known, remote_directory='/inbox')
    monkeypatch.setattr(sync, '_require_sftp_custody', lambda: None)
    simulated = FilesystemSftp(inbox)
    monkeypatch.setattr(sync.subprocess, 'run', simulated)
    with pytest.raises(ValueError):
        sync.SFTPTransport(**options).send(path, value['snapshot_id'])
    transport = sync.SFTPTransport(**options, allow_v3=True)
    transport.send(path, value['snapshot_id'])
    monkeypatch.setenv('IBD_ALLOW_SNAPSHOT_V3', 'yes')
    assert sync.import_inbox(inbox, db) == 1
    assert load_snapshot(db, allow_v3=True)['certificates'] == value['certificates']
    transport.send(path, value['snapshot_id'])
    assert sync.import_inbox(inbox, db) == 0


def test_operational_sender_v3_to_receiver_and_app(receiver, tmp_path, monkeypatch, offline_sender):
    from integracao_bd_dominio import sender
    from integracao_bd_dominio.stored_data import StoredSource
    from test_functional_consistency import client_for, sign_in
    inbox, db = receiver
    settings, connector, _ = offline_sender
    settings = replace(settings, snapshot_version=3, v3_operation_verified=True,
                       fonte_aso='monitoramento_saude', approved_companies=(1, 2))
    value = v3.__wrapped__()
    key, known = tmp_path / 'key', tmp_path / 'known'
    key.touch(); known.touch()
    transport = sync.SFTPTransport(host='lab.example', user='ibd', port=22, key_file=key,
        known_hosts=known, remote_directory='/inbox', allow_v3=True)
    monkeypatch.setattr(sync, '_require_sftp_custody', lambda: None)
    monkeypatch.setattr(sync.subprocess, 'run', FilesystemSftp(inbox))
    with pytest.raises(ValueError):
        sender.run_sender(settings, connect_fn=connector, transport=transport, extract_fn=lambda _: value)
    path = sender.run_sender(settings, connect_fn=connector, transport=transport,
                             extract_fn=lambda _: value, reference_date=date(2026, 11, 30))
    assert path.is_file()
    monkeypatch.setenv('IBD_ALLOW_SNAPSHOT_V3', 'yes')
    assert sync.import_inbox(inbox, db) == 1
    loaded = load_snapshot(db, allow_v3=True)
    assert loaded['fonte_aso'] == value['fonte_aso'] and loaded['certificates'] == value['certificates']
    client = client_for(monkeypatch, StoredSource(db, allow_v3=True))
    sign_in(client)
    assert client.get('/').status_code == 200
    assert client.get('/asos.pdf?company=1').status_code == 200
    client.close()


@pytest.mark.parametrize('failure', ['partial', 'corrupt'])
def test_v3_incomplete_or_corrupted_never_imported(receiver, monkeypatch, failure):
    inbox, db = receiver
    value = v3.__wrapped__()
    folder = inbox / ('attempt-' + uuid4().hex); folder.mkdir()
    payload = json.dumps(value).encode()
    path = folder / (value['snapshot_id'] + '.snapshot.json')
    path.write_bytes(payload)
    manifest = json.dumps(sync._manifest(payload, value, path.name)).encode()
    sync._manifest_path(path).write_bytes(manifest)
    if failure == 'corrupt':
        path.write_bytes(payload + b' ')
        (folder / 'ready').write_bytes(manifest)
    monkeypatch.setenv('IBD_ALLOW_SNAPSHOT_V3', 'yes')
    assert sync.import_inbox(inbox, db) == 0
    assert load_snapshot(db, allow_v3=True) is None
