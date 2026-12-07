"""Backup local de identidades; não restaura nem altera o banco de origem."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import sqlite3
import stat
import sys
import time
from uuid import uuid4

from integracao_bd_dominio.identity_store import _APP_ID
from integracao_bd_dominio.maintenance import _backup_directory


_REQUIRED = {
    "users": {"id", "login", "password_hash", "active", "administrator", "session_version"},
    "user_module_permissions": {"user_id", "module"},
    "user_company_permissions": {"user_id", "company_id"},
}


def _check_chain(path):
    if not path.is_absolute() or ".." in path.parts or path.anchor.startswith("\\\\"):
        raise ValueError("Caminho inválido")
    for item in (path, *path.parents):
        info = item.lstat()
        if (stat.S_ISLNK(info.st_mode) or
                getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
            raise ValueError("Caminho redirecionado")


def _check_identity(db):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("Integridade inválida")
    if (db.execute("PRAGMA application_id").fetchone() != (_APP_ID,) or
            db.execute("PRAGMA user_version").fetchone() != (1,)):
        raise ValueError("Identificação ou versão inválida")
    for table, columns in _REQUIRED.items():
        # Fixed table names, not user-provided SQL.
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is None:
            raise ValueError("Esquema de identidades inválido")
        rows = db.execute(f'PRAGMA table_info("{table}")').fetchall()
        if {row[1] for row in rows} != columns:
            raise ValueError("Esquema de identidades inválido")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("Relacionamentos inválidos")


def backup_identity(database, backup_directory):
    """Retorna nome, horário UTC e hash. Falhas preservam arquivos parciais."""
    source, directory = Path(database), Path(backup_directory)
    _check_chain(source)
    _check_chain(directory)
    if not stat.S_ISREG(source.lstat().st_mode) or not directory.is_dir():
        raise ValueError("Origem ou destino inválido")
    directory = _backup_directory(directory)
    timestamp = datetime.now(timezone.utc)
    token = str(uuid4())
    target = directory / f"identity-{timestamp:%Y%m%dT%H%M%SZ}-{token}.sqlite3"
    temporary = directory / f".identity-{token}.partial"
    if os.path.lexists(target):
        raise FileExistsError("Backup já existe")
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
    os.close(fd)
    deadline = time.monotonic() + 30

    def progress(_status, _remaining, _total):
        if time.monotonic() > deadline:
            raise TimeoutError("Cópia não concluída")

    # Do not use immutable=1: in WAL mode it could omit committed data.
    with (closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=5)) as original,
          closing(sqlite3.connect(temporary)) as copy):
        original.backup(copy, pages=128, progress=progress, sleep=0.05)
        _check_identity(copy)
    with temporary.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    # A hard link publishes atomically without overwriting. Unsupported filesystems fail closed.
    os.link(temporary, target)
    if not os.path.samefile(temporary, target):
        raise OSError("Identidade de publicação divergente")
    temporary.unlink()
    return target.name, timestamp.isoformat(), digest


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Argumentos inválidos. Consulte --help.\n")


def main(argv=None):
    parser = _Parser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--backup-directory", required=True)
    parser.add_argument("--confirm-custody-reviewed", action="store_true", required=True,
                        help="confirma aprovação independente dos diretórios e direitos efetivos")
    args = parser.parse_args(argv)
    try:
        name, timestamp, digest = backup_identity(args.database, args.backup_directory)
    except (Exception, KeyboardInterrupt):
        print("Backup não concluído. Preserve arquivos parciais para análise.", file=sys.stderr)
        return 1
    print(f"PASS arquivo={name} horario_utc={timestamp} sha256={digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
