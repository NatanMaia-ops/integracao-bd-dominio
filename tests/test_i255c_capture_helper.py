import importlib.util
import os
import sqlite3
from pathlib import Path
import pytest

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='helper operates on Linux POSIX volumes')

spec = importlib.util.spec_from_file_location('i255c_capture', Path('scripts/i255c_capture_helper.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_capture_publishes_only_valid_complete_bundle(tmp_path):
    source = tmp_path / 'source'
    target = tmp_path / 'backup'
    target.mkdir(mode=0o700)
    target.chmod(0o700)
    for name in module.COMPONENTS:
        (source / name).mkdir(parents=True)
    for name in ('panel/painel.sqlite3', 'identity/identity.sqlite3', 'ingestion/state.sqlite3'):
        with sqlite3.connect(source / name) as db:
            db.execute('create table sample (x integer)')
    result = module.capture(source, target, 'sample')
    assert result == target / 'sample'
    assert (result / 'manifest.json').exists()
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
    for name in module.COMPONENTS:
        (source / name).mkdir(parents=True)
    for name in ('panel/painel.sqlite3', 'identity/identity.sqlite3', 'ingestion/state.sqlite3'):
        with sqlite3.connect(source / name) as db:
            db.execute('create table sample (x integer)')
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
