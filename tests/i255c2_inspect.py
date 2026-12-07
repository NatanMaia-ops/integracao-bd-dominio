"""Read-only aggregate comparison of functional02 with its synthetic sources."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat

from integracao_bd_dominio.coordinated_backup import validate_bundle

bundle = Path('/backup/functional02')
validate_bundle(bundle)
manifest = json.loads((bundle / 'manifest.json').read_text(encoding='utf-8'))
recorded = json.loads((bundle / 'receiver/.ibd-backup-metadata.json').read_text(encoding='utf-8'))
summary = {'backup_valid': True, 'manifest_files': len(manifest['files']), 'components': {}}
for component in ('panel', 'identity', 'ingestion', 'inbox', 'custody', 'receipts', 'receiver'):
    source = Path('/source') / component
    backup = bundle / component
    source_files = {p.relative_to(source).as_posix(): p for p in source.rglob('*') if p.is_file()}
    backup_files = {p.relative_to(backup).as_posix(): p for p in backup.rglob('*') if p.is_file()}
    common = source_files.keys() & backup_files.keys()
    equal = 0
    changed = 0
    for relative in common:
        h1 = hashlib.file_digest(source_files[relative].open('rb'), 'sha256').hexdigest()
        h2 = hashlib.file_digest(backup_files[relative].open('rb'), 'sha256').hexdigest()
        if h1 == h2:
            equal += 1
        else:
            changed += 1
    summary['components'][component] = {
        'source_files': len(source_files), 'backup_files': len(backup_files),
        'same_hash': equal, 'different_hash': changed,
        'source_only': len(source_files.keys() - backup_files.keys()),
        'backup_only': len(backup_files.keys() - source_files.keys()),
    }
summary['permission_entries'] = len(recorded)
summary['permission_entries_matching_source'] = 0
for relative, expected in recorded.items():
    info = (Path('/source') / relative).lstat()
    if (info.st_uid == expected['uid'] and info.st_gid == expected['gid']
            and stat.S_IMODE(info.st_mode) == expected['mode']
            and stat.S_ISDIR(info.st_mode) == expected['directory']):
        summary['permission_entries_matching_source'] += 1
summary['sqlite_count'] = 3
summary['sqlite_logical_equal'] = {}
for relative in ('panel/painel.sqlite3', 'identity/identity.sqlite3', 'ingestion/state.sqlite3'):
    source_db = Path('/source') / relative
    backup_db = bundle / relative
    def logical_digest(path):
        digest = hashlib.sha256()
        with sqlite3.connect(f'file:{path}?mode=ro', uri=True) as db:
            db.execute('PRAGMA integrity_check').fetchall()
            tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            for table in tables:
                quoted = '"' + table.replace('"', '""') + '"'
                digest.update(json.dumps([table, db.execute('SELECT sql FROM sqlite_master WHERE type=\'table\' AND name=?', (table,)).fetchone()[0]], sort_keys=True).encode())
                rows = [json.dumps(row, sort_keys=True, default=lambda value: {'blob': value.hex()} if isinstance(value, bytes) else str(value), separators=(',', ':')) for row in db.execute(f'SELECT * FROM {quoted}')]
                for row in sorted(rows):
                    digest.update(row.encode())
        return digest.hexdigest()
    summary['sqlite_logical_equal'][relative.split('/')[0]] = logical_digest(source_db) == logical_digest(backup_db)
print(json.dumps(summary, sort_keys=True))
