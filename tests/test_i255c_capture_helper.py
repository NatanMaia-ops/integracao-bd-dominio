import importlib.util
import json
import os
import sqlite3
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import pytest

from integracao_bd_dominio import maintenance
from integracao_bd_dominio.incidents import initialize_history
from integracao_bd_dominio.snapshots import import_snapshot

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='helper operates on Linux POSIX volumes')


def _load_script(name, path):
    spec = importlib.util.spec_from_file_location(name, Path(path))
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


module = _load_script('i255c_capture_helper', 'scripts/i255c_capture_helper.py')
capture_controller = _load_script('i255c_capture', 'scripts/i255c_capture.py')
restore_controller = _load_script('i255c_restore', 'scripts/i255c_restore.py')


def _populate_source(source):
    for name in module.COMPONENTS:
        (source / name).mkdir(parents=True, exist_ok=True)
    for name in ('panel/painel.sqlite3', 'identity/identity.sqlite3', 'ingestion/state.sqlite3'):
        with sqlite3.connect(source / name) as db:
            db.execute('create table if not exists sample (x integer)')


def test_capture_publishes_only_valid_complete_bundle(tmp_path):
    source = tmp_path / 'source'
    target = tmp_path / 'backup'
    target.mkdir(mode=0o700)
    target.chmod(0o700)
    _populate_source(source)
    result = module.capture(source, target, 'sample')
    assert result == target / 'sample'
    assert (result / 'manifest.json').exists()
    assert stat.S_IMODE(result.stat().st_mode) == 0o700
    assert stat.S_IMODE((result / 'manifest.json').stat().st_mode) == 0o600
    assert stat.S_IMODE((result / 'receiver' / '.ibd-backup-metadata.json').stat().st_mode) == 0o600
    assert stat.S_IMODE(target.stat().st_mode) == 0o700
    with pytest.raises(FileExistsError):
        module.capture(source, target, 'sample')


def test_capture_failure_does_not_publish(tmp_path):
    source = tmp_path / 'source'
    target = tmp_path / 'backup'
    source.mkdir()
    target.mkdir(mode=0o700)
    target.chmod(0o700)
    with pytest.raises(Exception):
        module.capture(source, target, 'incomplete')
    assert not (target / 'incomplete').exists()


def _restore_fixture(tmp_path):
    source = tmp_path / 'source'
    backup_root = tmp_path / 'backups'
    backup_root.mkdir(mode=0o700)
    backup_root.chmod(0o700)
    _populate_source(source)
    bundle = module.capture(source, backup_root, 'valid')
    destinations = {name: tmp_path / ('restore-' + name) for name in module.COMPONENTS}
    for target in destinations.values():
        target.mkdir()
    return bundle, destinations


def test_restore_rejects_tampered_bundle_without_touching_destinations(tmp_path):
    bundle, destinations = _restore_fixture(tmp_path)
    with (bundle / 'panel/painel.sqlite3').open('ab') as stream:
        stream.write(b'corruption')
    with pytest.raises(ValueError):
        module.restore(tmp_path / 'backups', 'valid', destinations)
    assert all(not any(path.iterdir()) for path in destinations.values())


def test_restore_failure_marks_partial_destinations_incomplete(tmp_path, monkeypatch):
    bundle, destinations = _restore_fixture(tmp_path)
    monkeypatch.setenv('IBD_RESTORE_FAIL_AFTER', '2')
    with pytest.raises(OSError, match='Injected restore failure'):
        module.restore(tmp_path / 'backups', 'valid', destinations)
    assert all((path / 'RESTORE_INCOMPLETE').is_file() for path in destinations.values())
    assert all(not (path / 'RESTORE_VALIDATED').exists() for path in destinations.values())


@pytest.mark.parametrize('bad_mode', [0o750, 0o770, 0o755, 0o777, 0o2700, 0o1700, 0o500])
def test_capture_rejects_non_private_or_special_backup_modes(tmp_path, bad_mode):
    source = tmp_path / 'source'
    target = tmp_path / 'backup'
    _populate_source(source)
    target.mkdir(mode=0o700)
    target.chmod(bad_mode)
    try:
        with pytest.raises(ValueError, match='Backup directory must be private'):
            module.capture(source, target, 'badmode')
    finally:
        target.chmod(0o700)


def test_capture_and_restore_reject_symlink_backup_directory(tmp_path):
    source = tmp_path / 'source'
    real_dir = tmp_path / 'real-backup'
    link_dir = tmp_path / 'link-backup'
    _populate_source(source)
    real_dir.mkdir(mode=0o700)
    real_dir.chmod(0o700)
    link_dir.symlink_to(real_dir, target_is_directory=True)
    with pytest.raises(ValueError, match='Invalid backup directory'):
        module.capture(source, link_dir, 'via-link')
    module.capture(source, real_dir, 'real-bundle')
    destinations = {name: tmp_path / ('dest-' + name) for name in module.COMPONENTS}
    for path in destinations.values():
        path.mkdir()
    with pytest.raises(ValueError, match='Invalid backup directory'):
        module.restore(link_dir, 'real-bundle', destinations)


def test_capture_rejects_reserved_incidents_prefix_and_active_maintenance_lock(tmp_path):
    source = tmp_path / 'source'
    target = tmp_path / 'backup'
    _populate_source(source)
    target.mkdir(mode=0o700)
    target.chmod(0o700)
    with pytest.raises(ValueError, match='Invalid backup identifier'):
        module.capture(source, target, 'incidents-0123456789abcdef')
    lock_file = target / '.backup.lock'
    lock_file.write_text('pid=1 host=maint started=2026-12-07T00:00:00+00:00\n', encoding='ascii')
    with pytest.raises(RuntimeError, match='Maintenance lock is active'):
        module.capture(source, target, 'blocked-by-lock')
    assert not (target / 'blocked-by-lock').exists()


def test_capture_rejects_maintenance_lock_appearing_before_publication(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    target = tmp_path / 'backup'
    _populate_source(source)
    target.mkdir(mode=0o700)
    target.chmod(0o700)
    original_validate = module.validate_bundle

    def inject_lock_during_validate(stage):
        original_validate(stage)
        (target / '.backup.lock').write_text('pid=99 host=maint started=2026-12-07T00:00:00+00:00\n', encoding='ascii')

    monkeypatch.setattr(module, 'validate_bundle', inject_lock_during_validate)
    with pytest.raises(RuntimeError, match='Maintenance lock is active'):
        module.capture(source, target, 'race-lock')
    assert not (target / 'race-lock').exists()


def _fake_dir_stat(uid, gid, mode=0o700):
    return SimpleNamespace(st_mode=stat.S_IFDIR | mode, st_uid=uid, st_gid=gid)


def test_delegated_owner_policy_enforces_root_explicit_authorization():
    # Root accepts 0:0 with or without delegated owner.
    module._validate_backup_dir_stat(_fake_dir_stat(0, 0), euid=0, egid=0, allowed_owner=None)
    module._validate_backup_dir_stat(_fake_dir_stat(0, 0), euid=0, egid=0, allowed_owner=(10002, 10002))

    # Root rejects 10002:10002 unless explicitly authorized.
    with pytest.raises(ValueError, match='owner not authorized'):
        module._validate_backup_dir_stat(_fake_dir_stat(10002, 10002), euid=0, egid=0, allowed_owner=None)

    # Root accepts 10002:10002 when explicitly authorized.
    module._validate_backup_dir_stat(_fake_dir_stat(10002, 10002), euid=0, egid=0, allowed_owner=(10002, 10002))

    # Non-root never accepts delegated 10002:10002.
    with pytest.raises(ValueError, match='owner not authorized'):
        module._validate_backup_dir_stat(_fake_dir_stat(10002, 10002), euid=1000, egid=1000, allowed_owner=(10002, 10002))

    # Unauthorized UID/GID combinations are always rejected even when root + authorized.
    for bad_uid, bad_gid in (
        (10002, 0),
        (10002, 10001),
        (0, 10002),
        (10001, 10001),
        (10003, 10003),
        (65534, 65534),
    ):
        with pytest.raises(ValueError, match='owner not authorized'):
            module._validate_backup_dir_stat(
                _fake_dir_stat(bad_uid, bad_gid), euid=0, egid=0, allowed_owner=(10002, 10002)
            )


@pytest.mark.parametrize('bad_spec', ['10001:10001', '10003:10003', '0:0', '10002:0', '65534:65534', 'root', '10002'])
def test_parse_owner_spec_rejects_unauthorized_or_malformed_values(bad_spec):
    with pytest.raises(ValueError):
        module._parse_owner_spec(bad_spec)


def test_parse_owner_spec_accepts_only_maintenance_owner():
    assert module._parse_owner_spec(None) is None
    assert module._parse_owner_spec('') is None
    assert module._parse_owner_spec('10002:10002') == (10002, 10002)
    assert module._parse_owner_spec((10002, 10002)) == (10002, 10002)


def test_restore_rejects_bundle_owned_by_maintenance_uid_or_permissive_mode(tmp_path, monkeypatch):
    bundle, destinations = _restore_fixture(tmp_path)
    backup_root = tmp_path / 'backups'

    # Case 1: Permissive mode on bundle directory is rejected on real POSIX.
    bundle.chmod(0o750)
    try:
        with pytest.raises(ValueError, match='Bundle directory permissions or owner invalid'):
            module.restore(backup_root, 'valid', destinations)
    finally:
        bundle.chmod(0o700)

    # Case 2: Simulated root restore rejects bundle forged by UID 10002 inside 10002:10002 backup root.
    root_ino = backup_root.stat().st_ino
    bundle_ino = bundle.stat().st_ino
    real_fstat = os.fstat

    def fake_fstat_forged(fd):
        st = real_fstat(fd)
        if st.st_ino == root_ino:
            return SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=10002, st_gid=10002, st_dev=st.st_dev, st_ino=st.st_ino)
        if st.st_ino == bundle_ino:
            return SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=10002, st_gid=10002, st_dev=st.st_dev, st_ino=st.st_ino)
        return st

    monkeypatch.setattr(os, 'geteuid', lambda: 0)
    monkeypatch.setattr(os, 'getegid', lambda: 0)
    monkeypatch.setattr(os, 'fstat', fake_fstat_forged)
    with pytest.raises(ValueError, match='Bundle directory permissions or owner invalid'):
        module.restore(backup_root, 'valid', destinations, allowed_owner='10002:10002')
    assert all(not any(path.iterdir()) for path in destinations.values())


def test_restore_rejects_manifest_owned_by_non_root_when_root(tmp_path, monkeypatch):
    bundle, destinations = _restore_fixture(tmp_path)
    backup_root = tmp_path / 'backups'
    root_ino = backup_root.stat().st_ino
    bundle_ino = bundle.stat().st_ino
    real_fstat = os.fstat
    real_lstat = os.lstat

    def fake_fstat(fd):
        st = real_fstat(fd)
        if st.st_ino == root_ino:
            return SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=10002, st_gid=10002, st_dev=st.st_dev, st_ino=st.st_ino)
        if st.st_ino == bundle_ino:
            return SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=0, st_gid=0, st_dev=st.st_dev, st_ino=st.st_ino)
        return st

    def fake_lstat(path, *, dir_fd=None):
        st = real_lstat(path, dir_fd=dir_fd)
        if path == 'manifest.json' and dir_fd is not None:
            return SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=10002, st_gid=10002)
        return st

    monkeypatch.setattr(os, 'geteuid', lambda: 0)
    monkeypatch.setattr(os, 'getegid', lambda: 0)
    monkeypatch.setattr(os, 'fstat', fake_fstat)
    monkeypatch.setattr(os, 'lstat', fake_lstat)
    with pytest.raises(ValueError, match='Bundle metadata owner invalid'):
        module.restore(backup_root, 'valid', destinations, allowed_owner='10002:10002')


def test_maintenance_and_coordinated_capture_coexist_in_same_backup_dir(tmp_path):
    inbox = tmp_path / 'inbox'
    backups = tmp_path / 'backups'
    source = tmp_path / 'source'
    inbox.mkdir(mode=0o700)
    inbox.chmod(0o700)
    backups.mkdir(mode=0o700)
    backups.chmod(0o700)
    initialize_history(inbox)
    db = tmp_path / 'panel.sqlite3'
    import_snapshot(
        db,
        {
            'snapshot_id': str(uuid4()),
            'version': 1,
            'generated_at': datetime.now(UTC).isoformat(),
            'companies': [{'codi_emp': 1, 'nome_emp': 'Empresa Sintetica'}],
            'employees': [],
            'vacations': [],
            'certificates': [],
        },
    )
    old_panel_backup = maintenance.backup_sqlite(db, backups)
    old_ts = (datetime.now(UTC) - timedelta(days=120)).timestamp()
    os.utime(old_panel_backup, (old_ts, old_ts))
    keep_one = maintenance.backup_sqlite(db, backups)
    keep_two = maintenance.backup_sqlite(db, backups)

    _populate_source(source)
    bundle = module.capture(source, backups, 'coord-20261207')
    assert (bundle / 'manifest.json').is_file()

    # Maintenance backup and prune still work cleanly and never touch coordinated bundles.
    after_capture_backup = maintenance.backup_sqlite(db, backups)
    assert after_capture_backup.is_file()
    counts = maintenance.prune_files(inbox, db, backups)
    assert counts['backups'] == 1
    assert not old_panel_backup.exists()
    assert keep_one.exists() and keep_two.exists() and after_capture_backup.exists()
    assert (bundle / 'manifest.json').is_file()

    destinations = {name: tmp_path / ('restored-' + name) for name in module.COMPONENTS}
    for target in destinations.values():
        target.mkdir()
    module.restore(backups, 'coord-20261207', destinations)
    assert all((path / 'RESTORE_VALIDATED').read_text(encoding='ascii') == 'coord-20261207' for path in destinations.values())


def _sample_compose_config(prefix='ibd-prod-', maint_user='10002:10002', maint_ro=False):
    volumes = {name: {'name': prefix + name, 'external': True} for name in capture_controller.COMPONENTS}
    volumes['backups'] = {'name': prefix + 'backups', 'external': True}
    return {
        'volumes': volumes,
        'services': {
            'maintenance': {
                'user': maint_user,
                'volumes': [
                    {'type': 'volume', 'source': 'backups', 'target': '/backups', 'read_only': maint_ro},
                ],
            },
        },
    }


def test_capture_controller_resolves_delegated_owner_only_for_compose_backups_volume():
    cfg = _sample_compose_config()
    assert capture_controller._resolve_backup_owner(cfg, 'ibd-prod-backups') == '10002:10002'
    assert capture_controller._resolve_backup_owner(cfg, 'ibd-dedicated-root-backups') is None

    bad_user_cfg = _sample_compose_config(maint_user='10001:10001')
    with pytest.raises(ValueError, match='Unexpected maintenance owner'):
        capture_controller._resolve_backup_owner(bad_user_cfg, 'ibd-prod-backups')

    ro_mount_cfg = _sample_compose_config(maint_ro=True)
    with pytest.raises(ValueError, match='does not mount backups read-write'):
        capture_controller._resolve_backup_owner(ro_mount_cfg, 'ibd-prod-backups')


def test_capture_controller_blocks_active_writer_on_backup_volume(monkeypatch):
    volumes = {name: 'ibd-prod-' + name for name in capture_controller.COMPONENTS}

    def fake_run(args, *, capture=False):
        if args[1:3] == ['ps', '-q']:
            return 'container-maint\n'
        if args[1] == 'inspect':
            return json.dumps([{'Mounts': [{'Type': 'volume', 'Name': 'ibd-prod-backups', 'RW': True}]}])
        raise AssertionError(f'Unexpected command: {args}')

    monkeypatch.setattr(capture_controller, 'run', fake_run)
    with pytest.raises(RuntimeError, match='Active writer remains on protected volume'):
        capture_controller._assert_no_writers(volumes, 'ibd-prod', backup_volume='ibd-prod-backups')


def test_capture_controller_passes_allowed_owner_only_for_compose_backups(tmp_path, monkeypatch):
    cfg = _sample_compose_config()
    recorded_runs = []

    def fake_run(args, *, capture=False):
        recorded_runs.append(args)
        if 'config' in args:
            return json.dumps(cfg)
        if args[1:3] == ['volume', 'inspect']:
            return '[]'
        if 'ps' in args:
            return ''
        return ''

    monkeypatch.setattr(capture_controller, 'run', fake_run)
    args_compose_backup = SimpleNamespace(
        project='ibd-prod',
        compose='deploy/i25/compose.json',
        env_file='compose.env',
        backup_volume='ibd-prod-backups',
        backup_id='snap-01',
        image='ibd:test',
    )
    capture_controller._capture(None, tmp_path, args_compose_backup, None)
    docker_run = [cmd for cmd in recorded_runs if cmd[1] == 'run'][0]
    assert 'IBD_BACKUP_ALLOWED_OWNER=10002:10002' in docker_run

    recorded_runs.clear()
    args_external_backup = SimpleNamespace(
        project='ibd-prod',
        compose='deploy/i25/compose.json',
        env_file='compose.env',
        backup_volume='ibd-external-root-backup',
        backup_id='snap-02',
        image='ibd:test',
    )
    capture_controller._capture(None, tmp_path, args_external_backup, None)
    docker_run = [cmd for cmd in recorded_runs if cmd[1] == 'run'][0]
    assert not any('IBD_BACKUP_ALLOWED_OWNER=' in item for item in docker_run)


def test_restore_controller_blocks_active_writer_on_backup_volume_and_sets_allowed_owner(tmp_path, monkeypatch):
    cfg = _sample_compose_config()
    recorded_runs = []

    def fake_run_with_writer(args, capture=False):
        if 'config' in args:
            return json.dumps(cfg)
        if 'compose' in args and 'ps' in args:
            return ''
        if args[1:3] == ['ps', '-q']:
            return 'container-writer\n'
        if args[1] == 'inspect':
            return json.dumps([{'Mounts': [{'Type': 'volume', 'Name': 'ibd-prod-backups', 'RW': True}]}])
        return ''

    monkeypatch.setattr(restore_controller, 'run', fake_run_with_writer)
    args = SimpleNamespace(
        project='ibd-restore',
        compose='deploy/i25/compose.json',
        env_file='compose.env',
        backup_volume='ibd-prod-backups',
        backup_id='snap-01',
        image='ibd:test',
        destination_prefix='ibd-restore-synthetic-test-',
        authorized_destination_prefix=None,
    )
    with pytest.raises(RuntimeError, match='Active writer remains on backup volume'):
        restore_controller.restore_locked(args, tmp_path)

    def fake_run_clean(args, capture=False):
        recorded_runs.append(args)
        if 'config' in args:
            return json.dumps(cfg)
        if 'ps' in args:
            return ''
        return ''

    monkeypatch.setattr(restore_controller, 'run', fake_run_clean)
    restore_controller.restore_locked(args, tmp_path)
    docker_run = [cmd for cmd in recorded_runs if cmd[1] == 'run'][0]
    assert 'IBD_BACKUP_ALLOWED_OWNER=10002:10002' in docker_run
    assert 'ibd-prod-backups:/backup:ro' in docker_run
