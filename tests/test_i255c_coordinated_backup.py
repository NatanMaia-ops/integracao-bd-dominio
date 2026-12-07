import hashlib
import json
import sqlite3

import pytest

from integracao_bd_dominio import coordinated_backup


def bundle(tmp_path):
    for name in coordinated_backup.COMPONENTS:
        (tmp_path / name).mkdir()
    for path in ('panel/painel.sqlite3', 'identity/identity.sqlite3', 'ingestion/state.sqlite3'):
        with sqlite3.connect(tmp_path / path) as db:
            db.execute('create table example (id integer)')
    for name in ('inbox', 'custody', 'receipts', 'receiver'):
        (tmp_path / name / 'evidence').write_text(name)
    records = {}
    for file in tmp_path.rglob('*'):
        if file.is_file():
            records[file.relative_to(tmp_path).as_posix()] = hashlib.sha256(file.read_bytes()).hexdigest()
    (tmp_path / 'manifest.json').write_text(json.dumps({'version': 1, 'files': records}), encoding='utf-8')
    return tmp_path


def test_validate_bundle_rejects_missing_and_tampered_data(tmp_path):
    root = bundle(tmp_path)
    coordinated_backup.validate_bundle(root)
    (root / 'custody' / 'evidence').write_text('modified')
    with pytest.raises(ValueError):
        coordinated_backup.validate_bundle(root)


def test_validate_bundle_rejects_absent_component(tmp_path):
    root = bundle(tmp_path)
    (root / 'receipts' / 'evidence').unlink()
    with pytest.raises(ValueError):
        coordinated_backup.validate_bundle(root)

