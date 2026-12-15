"""Validacao de integridade para conjuntos coordenados, em desenvolvimento."""
import hashlib
import json
import re
import sqlite3
import stat
from pathlib import Path, PurePosixPath

COMPONENTS = ('panel', 'identity', 'ingestion', 'inbox', 'custody', 'receipts', 'receiver')
DATABASES = ('panel/painel.sqlite3', 'identity/identity.sqlite3', 'ingestion/state.sqlite3')


def validate_bundle(root):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError('Conjunto invalido')
    manifest = root / 'manifest.json'
    if manifest.is_symlink() or not manifest.is_file():
        raise ValueError('Manifesto ausente')
    try:
        data = json.loads(manifest.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError):
        raise ValueError('Manifesto invalido') from None
    if type(data) is not dict or set(data) != {'version', 'files'} or type(data['version']) is not int or data['version'] != 1 or type(data['files']) is not dict:
        raise ValueError('Manifesto invalido')
    expected = data['files']
    for name, digest in expected.items():
        if type(name) is not str or type(digest) is not str or not re.fullmatch('[0-9a-f]{64}', digest):
            raise ValueError('Entrada invalida')
        path = PurePosixPath(name)
        if path.is_absolute() or name != path.as_posix() or '..' in path.parts or len(path.parts) < 2 or path.parts[0] not in COMPONENTS:
            raise ValueError('Caminho invalido')
    if not set(DATABASES) <= expected.keys():
        raise ValueError('Banco ausente')
    actual = set()
    for component in COMPONENTS:
        directory = root / component
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError('Componente ausente')
        for path in directory.rglob('*'):
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                raise ValueError('Entrada invalida')
            if stat.S_ISREG(info.st_mode):
                name = path.relative_to(root).as_posix()
                actual.add(name)
                with path.open('rb') as stream:
                    if name not in expected or hashlib.file_digest(stream, 'sha256').hexdigest() != expected[name]:
                        raise ValueError('Integridade invalida')
    if actual != set(expected):
        raise ValueError('Arquivo ausente')
    for name in DATABASES:
        with sqlite3.connect((root / name).resolve().as_uri() + '?mode=ro', uri=True) as db:
            if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                raise ValueError('SQLite invalido')

