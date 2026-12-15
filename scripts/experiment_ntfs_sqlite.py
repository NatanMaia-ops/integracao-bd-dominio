"""Experimento SQLite descartável; não integra o armazenamento operacional."""
import ctypes
import hashlib
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from contextlib import ExitStack
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from integracao_bd_dominio.snapshots import validate_snapshot


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / (name + '.py'))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def payload(identifier):
    data = {'snapshot_id': identifier, 'version': 1, 'generated_at': '2025-01-01T00:00:00+00:00',
            'companies': [], 'employees': [], 'vacations': [], 'certificates': []}
    validate_snapshot(data)
    return json.dumps(data, separators=(',', ':')).encode()


def read_row(connection, identifier):
    row = connection.execute('SELECT size, sha256, payload FROM snapshots WHERE id=?', (identifier,)).fetchone()
    if row is None:
        return None
    size, digest, raw = row
    if size != len(raw) or digest != hashlib.sha256(raw).hexdigest():
        raise ValueError('integridade inválida')
    data = json.loads(raw)
    validate_snapshot(data)
    if data['snapshot_id'] != identifier or data['version'] != 1:
        raise ValueError('snapshot inválido')
    return data


def insert(connection, identifier):
    raw = payload(identifier)
    connection.execute('INSERT INTO snapshots VALUES (?, ?, ?, ?)',
                       (identifier, len(raw), hashlib.sha256(raw).hexdigest(), raw))


def main():
    private = module('ntfs_private_snapshot')
    provision = module('ntfs_homologation_directory')
    kernel, adv = private._api()
    sid = private._current_sid(kernel, adv)
    with tempfile.TemporaryDirectory(prefix='ibd-h058-') as temp:
        root = Path(temp)
        folder = root / 'IBD-HOMOLOGACAO-H058'
        provision.create_empty_directory(folder, sid)
        private.validate_private_directory(folder, operator_sid=sid, operational_dirs=[root / 'operacional'])
        with ExitStack() as stack:
            for part in (*reversed(folder.parents), folder):
                access = 0x30080 if part == folder else 0x20080
                handle = kernel.CreateFileW(str(part), access, 3, None, 3, 0x02200000, None)
                if handle in (None, ctypes.c_void_p(-1).value):
                    raise ctypes.WinError(ctypes.get_last_error())
                stack.callback(kernel.CloseHandle, handle)
                private._identity(kernel, handle, True)
            private._check_dacl(kernel, adv, handle, sid, directory=True)
            for directory in (root, folder):
                try:
                    directory.rename(directory.with_name(directory.name + '-moved'))
                except OSError:
                    pass
                else:
                    raise RuntimeError('guarda não bloqueou renomeação')
            db = folder / 'synthetic.sqlite'
            # Reserva exclusiva de nome; diretório privado guarda o caminho.
            with db.open('xb'):
                pass
            a = sqlite3.connect(db, isolation_level=None, timeout=1)
            stack.callback(a.close)
            if a.execute('PRAGMA journal_mode=PERSIST').fetchone()[0].lower() != 'persist':
                raise RuntimeError('journal incompatível')
            a.execute('PRAGMA synchronous=FULL')
            if a.execute('PRAGMA synchronous').fetchone()[0] != 2:
                raise RuntimeError('synchronous incompatível')
            a.execute('CREATE TABLE snapshots (id TEXT PRIMARY KEY, size INTEGER NOT NULL, sha256 TEXT NOT NULL, payload BLOB NOT NULL)')
            b = sqlite3.connect(db, isolation_level=None, timeout=1)
            stack.callback(b.close)
            first, second, third = (str(uuid.uuid4()) for _ in range(3))
            a.execute('BEGIN IMMEDIATE')
            insert(a, first)
            assert read_row(b, first) is None
            assert (folder / 'synthetic.sqlite-journal').is_file()
            a.execute('COMMIT')
            assert read_row(b, first)['snapshot_id'] == first
            a.execute('BEGIN IMMEDIATE')
            insert(a, second)
            a.execute('ROLLBACK')
            assert read_row(b, second) is None
            before = a.execute('SELECT size,sha256,payload FROM snapshots WHERE id=?', (first,)).fetchone()
            try:
                insert(a, first)
                raise RuntimeError('duplicata aceita')
            except sqlite3.IntegrityError:
                pass
            assert a.execute('SELECT size,sha256,payload FROM snapshots WHERE id=?', (first,)).fetchone() == before
            raw = payload(third)
            child = ('import os,sqlite3,sys; c=sqlite3.connect(sys.argv[1],isolation_level=None); '
                     'c.execute("PRAGMA journal_mode=PERSIST"); c.execute("PRAGMA synchronous=FULL"); '
                     'c.execute("BEGIN IMMEDIATE"); '
                     'c.execute("INSERT INTO snapshots VALUES (?,?,?,?)",(sys.argv[2],int(sys.argv[3]),sys.argv[4],bytes.fromhex(sys.argv[5]))); '
                     'os._exit(23)')
            result = subprocess.run([sys.executable, '-I', '-c', child, str(db), third, str(len(raw)),
                                     hashlib.sha256(raw).hexdigest(), raw.hex()], capture_output=True)
            assert result.returncode == 23
            b.close()
            recovered = sqlite3.connect(db, isolation_level=None, timeout=1)
            stack.callback(recovered.close)
            assert read_row(recovered, third) is None and read_row(recovered, first)['snapshot_id'] == first
            assert recovered.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
            assert not list(folder.glob('*.json'))
            print('SQLITE_EXPERIMENTO PASS journal=PERSIST synchronous=FULL')
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        print('SQLITE_EXPERIMENTO FAIL tipo=' + type(error).__name__ + ' win32=' + str(getattr(error, 'winerror', None) or 0))
        raise SystemExit(1)
