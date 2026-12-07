"""SQLite de homologação na pasta NTFS autorizada; sem publicação externa."""
import ctypes
import importlib.util
import os
import sqlite3
from contextlib import contextmanager, ExitStack
from pathlib import Path


def _load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


@contextmanager
def _open(directory, *, operator_sid, operational_dirs, create):
    private = _load('ntfs_private_snapshot')
    transactions = _load('isolated_sqlite_transactions')
    private.validate_private_directory(directory, operator_sid=operator_sid, operational_dirs=operational_dirs)
    target = Path(directory)
    kernel, adv = private._api()
    with ExitStack() as stack:
        for part in (*reversed(target.parents), target):
            handle = kernel.CreateFileW(str(part), 0x30081 if part == target else 0x20081,
                                        3, None, 3, 0x02200000, None)
            if handle in (None, ctypes.c_void_p(-1).value):
                raise ValueError('Diretório indisponível')
            stack.callback(kernel.CloseHandle, handle)
            private._identity(kernel, handle, True)
        private._check_dacl(kernel, adv, handle, operator_sid, directory=True)
        # Um handle sem compartilhamento coordena todos os acessos deste módulo.
        lock_path = target / '.ibd-coordination.lock'
        lock = kernel.CreateFileW(str(lock_path), 0xC0020080, 0, None, 4, 0x00200000, None)
        if lock in (None, ctypes.c_void_p(-1).value):
            raise RuntimeError('Armazenamento privado em uso')
        stack.callback(kernel.CloseHandle, lock)
        private._identity(kernel, lock, False)
        private._check_dacl(kernel, adv, lock, operator_sid, directory=False)
        db = target / 'homologacao.sqlite'
        journal = target / 'homologacao.sqlite-journal'
        if any(os.path.lexists(target / name) for name in ('homologacao.sqlite-wal', 'homologacao.sqlite-shm')):
            raise ValueError('Arquivos SQLite auxiliares incompatíveis')

        def inspect(path, *, required):
            handle = kernel.CreateFileW(str(path), 0x20080, 7, None, 3, 0x00200000, None)
            if handle in (None, ctypes.c_void_p(-1).value):
                code = ctypes.get_last_error()
                if not required and code == 2:
                    return None
                raise ValueError('Arquivo indisponível')
            try:
                identity = private._identity(kernel, handle, False)
                private._check_dacl(kernel, adv, handle, operator_sid, directory=False)
                return identity
            finally:
                kernel.CloseHandle(handle)

        identity = inspect(db, required=False)
        journal_identity = inspect(journal, required=False)
        if identity is None:
            if not create:
                raise ValueError('Banco ausente')
            with db.open('xb'):
                pass
            identity = inspect(db, required=True)
            new = True
        else:
            new = False
        if not create:
            # A leitura falha fechada se não houver journal persistente protegido.
            # Os handles negam FILE_SHARE_DELETE até depois do fechamento SQLite.
            for pinned_path, expected_identity in ((db, identity), (journal, journal_identity)):
                if expected_identity is None:
                    raise ValueError('Arquivo de custódia ausente')
                pinned = kernel.CreateFileW(str(pinned_path), 0x20081, 3, None, 3, 0x00200000, None)
                if pinned in (None, ctypes.c_void_p(-1).value):
                    raise ValueError('Custódia indisponível')
                stack.callback(kernel.CloseHandle, pinned)
                if private._identity(kernel, pinned, False) != expected_identity:
                    raise ValueError('Arquivo de custódia divergente')
                private._check_dacl(kernel, adv, pinned, operator_sid, directory=False)
        if not new:
            with db.open('rb') as stream:
                header = stream.read(20)
            if len(header) != 20 or header[:16] != b'SQLite format 3\x00' or header[18:20] != b'\x01\x01':
                raise ValueError('Modo SQLite incompatível')
        connection = sqlite3.connect(db, isolation_level=None, timeout=5)
        stack.callback(connection.close)
        if not new and connection.execute('PRAGMA journal_mode').fetchone()[0].lower() not in ('delete', 'persist'):
            raise ValueError('Journal SQLite incompatível')
        if inspect(db, required=True) != identity:
            raise ValueError('Banco divergente')
        if not new:
            objects = connection.execute("SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall()
            expected = 'CREATE TABLE snapshots (id TEXT PRIMARY KEY, size INTEGER NOT NULL, sha256 TEXT NOT NULL, payload BLOB NOT NULL)'
            if objects != [('table', 'snapshots', expected)]:
                raise ValueError('Banco incompatível')
        transactions.configure(connection)
        current_journal = inspect(journal, required=True)
        if journal_identity is not None and current_journal != journal_identity:
            raise ValueError('Journal divergente')
        yield connection, transactions
        if inspect(db, required=True) != identity:
            raise ValueError('Banco divergente')
        if inspect(journal, required=True) != current_journal:
            raise ValueError('Journal divergente')


def write_private_snapshot(directory, payload, *, operator_sid, operational_dirs, allow_v3=False):
    _load('isolated_sqlite_transactions')._decode(payload, allow_v3=allow_v3)
    with _open(directory, operator_sid=operator_sid, operational_dirs=operational_dirs, create=True) as (connection, transactions):
        return transactions.insert_snapshot(connection, payload, allow_v3=allow_v3)


def read_private_snapshot(directory, identifier, *, operator_sid, operational_dirs, allow_v3=False):
    with _open(directory, operator_sid=operator_sid, operational_dirs=operational_dirs, create=False) as (connection, transactions):
        return transactions.read_snapshot(connection, identifier, allow_v3=allow_v3)


def capture_private_payload(directory, identifier, *, operator_sid, operational_dirs, allow_v3=False):
    from integracao_bd_dominio.sftp_payload import from_private_snapshot
    with _open(directory, operator_sid=operator_sid, operational_dirs=operational_dirs, create=False) as (connection, transactions):
        snapshot = transactions.read_snapshot(connection, identifier, allow_v3=allow_v3)
        if snapshot is None:
            raise ValueError('Snapshot ausente')
        return from_private_snapshot(snapshot, allow_v3=allow_v3)
