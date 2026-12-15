"""Backup, restauração offline e retenção local de arquivos privados."""

import argparse
import json
import os
import re
import sqlite3
import stat
import tempfile
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from integracao_bd_dominio import incidents
from integracao_bd_dominio.snapshots import (
    _sqlite_read_gid,
    apply_sqlite_permissions,
    database_path,
    load_snapshot,
)
from integracao_bd_dominio.sync import (
    _private_directory,
    exclusive_run,
    receiver_layout,
)

BACKUP_NAME = re.compile(r"panel-\d{8}T\d{6}Z-[0-9a-f-]{36}\.sqlite3")
SNAPSHOT_NAME = re.compile(r"([0-9a-f-]{36})\.snapshot\.json")
QUARANTINE_NAME = re.compile(r"[0-9a-f-]{36}\.snapshot\.json\.[0-9a-f]{32}\.invalid")


def _positive_env(name, default):
    try:
        value = int(os.environ.get(name, str(default)))
    except ValueError as error:
        raise ValueError(f"Configuração inválida: {name}") from error
    if not 1 <= value <= 3650:
        raise ValueError(f"Configuração fora do intervalo: {name}")
    return value


@dataclass(frozen=True)
class RetentionPolicy:
    snapshots_days: int = 30
    quarantine_days: int = 14
    backups_days: int = 90
    keep_backups: int = 2

    @classmethod
    def from_env(cls):
        return cls(
            snapshots_days=_positive_env("IBD_RETENTION_SNAPSHOT_DAYS", 30),
            quarantine_days=_positive_env("IBD_RETENTION_QUARANTINE_DAYS", 14),
            backups_days=_positive_env("IBD_RETENTION_BACKUP_DAYS", 90),
            keep_backups=_positive_env("IBD_RETENTION_KEEP_BACKUPS", 2),
        )


def _backup_directory(value):
    if Path(value).expanduser().is_symlink():
        raise ValueError("Diretório de backup não pode ser link simbólico")
    directory = _private_directory(value)
    if os.name != "nt":
        info = directory.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Permissões do diretório de backup inválidas")
    return directory


def _regular_child(path, directory, pattern):
    if (
        path.parent != directory
        or not pattern.fullmatch(path.name)
        or path.is_symlink()
    ):
        raise ValueError("Arquivo fora do diretório autorizado")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Arquivo não regular")
    if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("Permissões do arquivo inválidas")
    return info


def _quarantine_child(path, directory, owners):
    """Entrada da quarentena privada: o unlink remove só o nome, sem seguir links.

    Retorna None para entrada não regular (ex.: diretório trocado pelo remetente
    durante a quarentena), que é preservada para inspeção manual.
    """
    if path.parent != directory or not QUARANTINE_NAME.fullmatch(path.name):
        raise ValueError("Arquivo fora do diretório autorizado")
    info = path.lstat()
    if os.name != "nt" and info.st_uid not in owners:
        raise ValueError("Proprietário do arquivo em quarentena inválido")
    if not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
        return None
    return info


def _entry_identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
    )


def _shared_snapshot_entry(path, layout):
    """Valida entrada do inbox compartilhado.

    Retorna None quando a entrada é inválida mas pertence ao UID remetente: só
    essa conta consegue criá-la, então é preservada para inspeção em vez de
    bloquear a retenção. Anomalias de qualquer outro dono continuam fatais.
    """
    if path.parent != layout.inbox or not SNAPSHOT_NAME.fullmatch(path.name):
        raise ValueError("Arquivo fora do diretório autorizado")
    info = path.lstat()
    try:
        layout.check_file(info)
    except ValueError:
        if info.st_uid == layout.file_uid:
            return None
        raise
    return info


def _prune_shared_snapshots(layout, days, protected_id, pending_names):
    """Retenção do inbox compartilhado; devolve (removidos, preservados)."""
    valid = []
    preserved = 0
    for path in layout.inbox.iterdir():
        if not SNAPSHOT_NAME.fullmatch(path.name):
            continue
        if path.name in pending_names:
            preserved += 1
            continue
        info = _shared_snapshot_entry(path, layout)
        if info is None:
            preserved += 1
        else:
            valid.append((path, info))
    if not valid:
        return 0, preserved
    newest = max(valid, key=lambda entry: entry[1].st_mtime_ns)[0]
    cutoff = datetime.now(UTC) - timedelta(days=days)
    removed = 0
    for path, info in valid:
        if path == newest or SNAPSHOT_NAME.fullmatch(path.name)[1] == protected_id:
            continue
        if datetime.fromtimestamp(info.st_mtime, UTC) >= cutoff:
            continue
        # O remetente pode trocar o próprio arquivo após a seleção: só remove a
        # mesma entrada validada; qualquer troca é preservada, nunca apagada.
        try:
            current = path.lstat()
        except FileNotFoundError:
            continue
        if _entry_identity(current) != _entry_identity(info):
            preserved += 1
            continue
        try:
            path.unlink()
        except FileNotFoundError:
            continue
        except IsADirectoryError:
            preserved += 1  # Trocado por diretório entre o lstat e o unlink.
            continue
        removed += 1
    return removed, preserved


def _check_sqlite(path):
    with path.open("rb") as stream:
        if stream.read(16) != b"SQLite format 3\x00":
            raise ValueError("Backup SQLite inválido")
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as connection:
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Backup SQLite inválido")
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'snapshot_meta'"
            ).fetchone()
            is None
        ):
            raise ValueError("Backup sem snapshot válido")
        if (
            connection.execute(
                "SELECT snapshot_id FROM snapshot_meta LIMIT 1"
            ).fetchone()
            is None
        ):
            raise ValueError("Backup sem snapshot válido")


def _backup_identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _backup_prune_candidates(directory, policy):
    """Verify every named backup before permitting any backup deletion."""
    verified = []
    for path in directory.iterdir():
        if not BACKUP_NAME.fullmatch(path.name):
            continue
        before = _regular_child(path, directory, BACKUP_NAME)
        try:
            _check_sqlite(path)
        except ValueError:
            intact = False
        except sqlite3.DatabaseError as error:
            if type(error) is not sqlite3.DatabaseError:
                raise  # Operational/IO failures are inconclusive: retain everything.
            intact = False
        else:
            intact = True
        after = _regular_child(path, directory, BACKUP_NAME)
        if _backup_identity(before) != _backup_identity(after):
            raise ValueError("Backup alterado durante verificação")
        verified.append((path, after, intact))

    intact = sorted(
        (entry for entry in verified if entry[2]),
        key=lambda entry: entry[1].st_mtime_ns,
        reverse=True,
    )
    if not intact:
        return []
    protected = {path for path, _, _ in intact[: max(2, policy.keep_backups)]}
    cutoff = datetime.now(UTC) - timedelta(days=policy.backups_days)
    return [
        (path, info)
        for path, info, _ in verified
        if path not in protected and datetime.fromtimestamp(info.st_mtime, UTC) < cutoff
    ]


def _copy_sqlite(source, directory):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=directory, prefix=".backup-", suffix=".tmp", delete=False
        ) as stream:
            temporary = Path(stream.name)
        if os.name != "nt":
            temporary.chmod(0o600)
        with (
            closing(
                sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)
            ) as original,
            closing(sqlite3.connect(temporary)) as copy,
        ):
            original.backup(copy)
        _check_sqlite(temporary)
        return temporary
    except Exception:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise


def _backup_unlocked(database, directory):
    db = database_path(database)
    if not db.is_file():
        raise ValueError("SQLite inexistente")
    temporary = _copy_sqlite(db, directory)
    try:
        filename = f"panel-{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{uuid4()}.sqlite3"
        target = directory / filename
        os.link(temporary, target)  # Publicação atômica e sem sobrescrever destino.
        return target
    finally:
        temporary.unlink(missing_ok=True)


def backup_sqlite(database, backup_directory):
    directory = _backup_directory(backup_directory)
    with exclusive_run(directory, "backup"):
        return _backup_unlocked(database, directory)


def restore_sqlite(
    backup_file, database, backup_directory, inbox_directory, *, offline_confirmed=False
):
    """Restaura somente com serviços parados e confirmação explícita do operador."""
    if not offline_confirmed:
        raise ValueError("Restauração exige confirmação de serviços parados")
    directory = _backup_directory(backup_directory)
    layout = receiver_layout(inbox_directory)
    backup = Path(backup_file).expanduser()
    if not backup.is_absolute() or backup.parent.resolve() != directory:
        raise ValueError("Backup fora do diretório autorizado")
    _regular_child(backup, directory, BACKUP_NAME)
    db = database_path(database)
    read_gid = _sqlite_read_gid()
    if not db.parent.is_dir():
        raise ValueError("Diretório do SQLite inexistente")
    with exclusive_run(layout.control, "receiver"), exclusive_run(directory, "backup"):
        _check_sqlite(backup)
        temporary = _copy_sqlite(backup, db.parent)
        try:
            apply_sqlite_permissions(temporary, read_gid=read_gid)
            if db.exists():
                _backup_unlocked(db, directory)  # Cópia anterior obrigatória.
            os.replace(temporary, db)
        finally:
            temporary.unlink(missing_ok=True)


def _eligible_files(directory, pattern, cutoff, excluded=()):
    for path in directory.iterdir():
        if path.name in excluded or not pattern.fullmatch(path.name):
            continue
        info = _regular_child(path, directory, pattern)
        if datetime.fromtimestamp(info.st_mtime, UTC) < cutoff:
            yield path


def _prune_snapshots(directory, days, protected_id, pending_names=()):
    all_snapshots = [
        path
        for path in directory.iterdir()
        if SNAPSHOT_NAME.fullmatch(path.name) and path.name not in pending_names
    ]
    if not all_snapshots:
        return 0
    for path in all_snapshots:
        _regular_child(path, directory, SNAPSHOT_NAME)
    newest = max(all_snapshots, key=lambda path: path.stat().st_mtime_ns)
    cutoff = datetime.now(UTC) - timedelta(days=days)
    removed = 0
    for path in _eligible_files(directory, SNAPSHOT_NAME, cutoff, pending_names):
        if path == newest or SNAPSHOT_NAME.fullmatch(path.name)[1] == protected_id:
            continue
        path.unlink()
        removed += 1
    return removed


def prune_files(
    inbox_directory, database, backup_directory, *, sender_directory=None, policy=None
):
    """Remove somente arquivos antigos e nomeados pelo projeto, sob seus locks."""
    if os.environ.get('IBD_RECEIVER_CUSTODY_DIR'):
        raise ValueError('Limpeza legada indisponível com custódia separada; preserve as evidências')
    policy = policy or RetentionPolicy.from_env()
    layout = receiver_layout(inbox_directory)
    backups = _backup_directory(backup_directory)
    db = database_path(database)
    counts = {
        "snapshots": 0,
        "quarantine": 0,
        "backups": 0,
        "sender": 0,
        "inspection": 0,  # Entradas preservadas para inspeção manual (só contagem).
    }
    owners = {os.getuid()} if os.name != "nt" else set()
    if layout.shared:
        owners.add(layout.file_uid)
    with exclusive_run(layout.control, "receiver"), exclusive_run(backups, "backup"):
        pending = incidents.pending_quarantines(layout.control)
        pending_names = {item["file_name"] for item in pending}
        pending_destinations = {item["destination"] for item in pending}
        expired_backups = _backup_prune_candidates(backups, policy)
        current = load_snapshot(db)
        protected = current["snapshot_id"] if current else None
        if layout.shared:
            counts["snapshots"], counts["inspection"] = _prune_shared_snapshots(
                layout, policy.snapshots_days, protected, pending_names
            )
        else:
            # Modo legado: verificação histórica e fail-closed inalterados.
            counts["snapshots"] = _prune_snapshots(
                layout.inbox, policy.snapshots_days, protected, pending_names
            )
        quarantine = layout.control / ".quarantine"
        if quarantine.exists():
            if quarantine.is_symlink() or not quarantine.is_dir():
                raise ValueError("Quarentena inválida")
            if os.name != "nt" and (
                quarantine.stat().st_uid != os.getuid()
                or quarantine.stat().st_mode & 0o077
            ):
                raise ValueError("Permissões da quarentena inválidas")
            cutoff = datetime.now(UTC) - timedelta(days=policy.quarantine_days)
            for path in quarantine.iterdir():
                if not QUARANTINE_NAME.fullmatch(path.name):
                    continue
                if path.name in pending_destinations:
                    counts["inspection"] += 1
                    continue
                info = _quarantine_child(path, quarantine, owners)
                if info is None:
                    counts["inspection"] += 1
                    continue
                if datetime.fromtimestamp(info.st_mtime, UTC) < cutoff:
                    path.unlink()
                    counts["quarantine"] += 1
        for path, checked_info in expired_backups:
            current_info = _regular_child(path, backups, BACKUP_NAME)
            if _backup_identity(current_info) != _backup_identity(checked_info):
                raise ValueError("Backup alterado antes da exclusão")
            path.unlink()
            counts["backups"] += 1
    if sender_directory is not None:
        sender = _private_directory(sender_directory)
        with exclusive_run(sender, "sender"):
            status = sender / "sender.status.json"
            protected = None
            if status.exists():
                if status.is_symlink() or status.stat().st_size > 4096:
                    raise ValueError("Status do remetente inválido")
                protected = json.loads(status.read_bytes()).get("snapshot_id")
            counts["sender"] = _prune_snapshots(
                sender, policy.snapshots_days, protected
            )
    return counts


def _incident_backup_directory(layout, value):
    directory = _backup_directory(value)
    for operational in (layout.control, layout.inbox):
        if (
            directory == operational
            or directory in operational.parents
            or operational in directory.parents
        ):
            raise ValueError("O backup de incidentes exige diretório separado")
    return directory


def _manage_incidents(args):
    layout = receiver_layout(args.inbox)
    with exclusive_run(layout.control, "receiver"):
        if args.command == "init-incidents":
            incidents.initialize_history(layout.control)
        elif args.command == "adopt-incidents":
            incidents.adopt_history(
                layout.control,
                offline_confirmed=args.offline_confirmed,
                resume_identity=args.resume_identity,
            )
        elif args.command == "backup-incidents":
            directory = _incident_backup_directory(layout, args.backup_dir)
            bundle = incidents.backup_history(layout.control, directory)
            print(f"Conjunto de incidentes: {bundle.name}")
        else:
            directory = _incident_backup_directory(layout, args.backup_dir)
            incidents.restore_history(
                layout.control,
                directory,
                args.bundle,
                history_id=args.history_id,
                offline_confirmed=args.offline_confirmed,
                reconciled=args.reconciled,
            )


def main():
    parser = argparse.ArgumentParser(description="Manutenção local do IBD-5")
    command = parser.add_subparsers(dest="command", required=True)
    backup = command.add_parser("backup")
    backup.add_argument("--database", required=True)
    backup.add_argument("--backup-dir", required=True)
    prune = command.add_parser("prune")
    prune.add_argument("--inbox", required=True)
    prune.add_argument("--database", required=True)
    prune.add_argument("--backup-dir", required=True)
    prune.add_argument("--sender-dir")
    restore = command.add_parser("restore")
    restore.add_argument("--backup-file", required=True)
    restore.add_argument("--database", required=True)
    restore.add_argument("--backup-dir", required=True)
    restore.add_argument("--inbox", required=True)
    restore.add_argument("--offline-confirmed", action="store_true")
    init_history = command.add_parser("init-incidents")
    init_history.add_argument("--inbox", required=True)
    adopt_history = command.add_parser("adopt-incidents")
    adopt_history.add_argument("--inbox", required=True)
    adopt_history.add_argument(
        "--offline-confirmed", action="store_true", required=True
    )
    adopt_history.add_argument("--resume-identity")
    backup_history = command.add_parser("backup-incidents")
    backup_history.add_argument("--inbox", required=True)
    backup_history.add_argument("--backup-dir", required=True)
    restore_history = command.add_parser("restore-incidents")
    restore_history.add_argument("--inbox", required=True)
    restore_history.add_argument("--backup-dir", required=True)
    restore_history.add_argument("--bundle", required=True)
    restore_history.add_argument("--history-id", required=True)
    restore_history.add_argument(
        "--offline-confirmed", action="store_true", required=True
    )
    restore_history.add_argument("--reconciled", action="store_true", required=True)
    args = parser.parse_args()
    try:
        if args.command == "backup":
            backup_sqlite(args.database, args.backup_dir)
            print("Backup validado e publicado.")
        elif args.command == "prune":
            counts = prune_files(
                args.inbox,
                args.database,
                args.backup_dir,
                sender_directory=args.sender_dir,
            )
            print(
                "Retenção concluída: "
                + ", ".join(f"{key}={value}" for key, value in counts.items())
            )
        elif args.command == "restore":
            restore_sqlite(
                args.backup_file,
                args.database,
                args.backup_dir,
                args.inbox,
                offline_confirmed=args.offline_confirmed,
            )
            print("Restauração concluída; valide o painel antes de reiniciar serviços.")
        else:
            _manage_incidents(args)
            print("Operação administrativa de incidentes concluída.")
    except Exception:  # noqa: BLE001 - mensagens SQLite podem conter dados privados
        raise SystemExit(
            "Manutenção falhou; dados anteriores preservados quando possível."
        ) from None


if __name__ == "__main__":
    main()
