"""Histórico privado de incidentes do receptor."""

import os
import re
import sqlite3
import stat
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

_SNAPSHOT_NAME = re.compile(r"[0-9a-f-]{36}\.snapshot\.json\Z")
_ALLOWED_TYPES = frozenset({"rejected", "inspection_required"})
_ALLOWED_REASONS = frozenset({"invalid_snapshot", "unsafe_entry"})
_LEGACY_COLUMNS = [
    "event_id",
    "occurred_at",
    "event_type",
    "file_name",
    "reason_code",
    "quarantine_status",
    "resolution_status",
    "resolved_at",
]
_PLAN_COLUMNS = ("entry_identity", "rename_identity", "destination")


def is_snapshot_name(name):
    return _SNAPSHOT_NAME.fullmatch(name) is not None


def _is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _entry(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _database_path(state_directory):
    state = Path(state_directory).absolute()
    info = _entry(state)
    if info is None or _is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise ValueError("Diretório de estado inválido")

    if os.name != "nt":
        if (
            info.st_uid != os.getuid()
            or info.st_mode & 0o027
            or info.st_mode & 0o700 != 0o700
        ):
            raise ValueError("Diretório de estado com permissões inválidas")
        # Um ancestral gravável por outra identidade permitiria trocar todo
        # o diretório entre lstat e sqlite3.connect. /tmp sticky é aceitável
        # quando o filho também pertence a uma identidade confiável.
        for parent in state.parents:
            ancestor = parent.lstat()
            if (
                not stat.S_ISDIR(ancestor.st_mode)
                or ancestor.st_uid not in {0, os.getuid()}
                or (ancestor.st_mode & 0o022 and not ancestor.st_mode & stat.S_ISVTX)
            ):
                raise ValueError("Ancestral do histórico com permissões inválidas")

    return state / "incidents.sqlite3"


def _check_file(path):
    info = _entry(path)
    if info is None:
        return None
    if _is_link(info):
        raise ValueError("Banco de incidentes ou auxiliar não pode ser link simbólico")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(
            "Banco de incidentes ou auxiliar não é arquivo privado regular"
        )
    if os.name != "nt" and (
        info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600
    ):
        raise ValueError("Banco de incidentes ou auxiliar com permissões inválidas")
    return info


def _check_auxiliaries(path):
    for suffix in ("-wal", "-shm"):
        if _entry(path.with_name(path.name + suffix)) is not None:
            raise ValueError("WAL não é aceito no histórico de incidentes")
    return _check_file(path.with_name(path.name + "-journal"))


def _connect(state_directory, *, existing_only=False):
    path = _database_path(state_directory)
    state = path.parent.lstat()
    before = _check_file(path)
    journal = _check_auxiliaries(path)
    if before is None:
        if journal is not None:
            raise ValueError("Journal de incidentes sem banco correspondente")
        if existing_only:
            return None
        try:
            descriptor = os.open(
                path,
                os.O_CREAT | os.O_EXCL | os.O_RDWR,
                0o600,
            )
        except FileExistsError:
            pass
        else:
            os.close(descriptor)
        before = _check_file(path)
    if before is None:
        raise ValueError("Banco de incidentes desapareceu")
    connection = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)
    try:
        _database_path(state_directory)
        after = _check_file(path)
        if (
            not os.path.samestat(state, path.parent.lstat())
            or after is None
            or not os.path.samestat(before, after)
        ):
            raise ValueError("Banco de incidentes substituído durante abertura")
        _check_auxiliaries(path)
        _initialize(connection)
    except BaseException:
        connection.close()
        raise
    return connection


def _initialize(connection):
    if connection.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
        raise ValueError("Modo de journal do histórico incompatível")
    connection.execute("PRAGMA synchronous = EXTRA")
    connection.execute("BEGIN IMMEDIATE")
    with connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            raise ValueError("Versão do histórico de incidentes incompatível")
        columns = [row[1] for row in connection.execute("PRAGMA table_info(incidents)")]
        if version == 0 and not columns:
            connection.execute(
                """
                CREATE TABLE incidents (
                    event_id TEXT PRIMARY KEY,
                    occurred_at TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    reason_code TEXT NOT NULL,
                    quarantine_status TEXT NOT NULL,
                    resolution_status TEXT NOT NULL,
                    resolved_at TEXT
                )
                """
            )
            columns = _LEGACY_COLUMNS
        if version == 0 and columns == _LEGACY_COLUMNS:
            for column in _PLAN_COLUMNS:
                connection.execute(f"ALTER TABLE incidents ADD COLUMN {column} TEXT")
            connection.execute(
                "CREATE UNIQUE INDEX incident_entry "
                "ON incidents(file_name, entry_identity, event_type)"
            )
            connection.execute(
                "CREATE UNIQUE INDEX incident_destination ON incidents(destination)"
            )
            connection.execute("PRAGMA user_version = 1")
        elif version == 0 or columns != [*_LEGACY_COLUMNS, *_PLAN_COLUMNS]:
            raise ValueError("Esquema do histórico de incidentes incompatível")


def record_incident(
    state_directory,
    *,
    event_type,
    file_name,
    reason_code,
    entry_identity=None,
    rename_identity=None,
):
    """Registra uma ocorrência sem armazenar conteúdo do snapshot."""
    if event_type not in _ALLOWED_TYPES:
        raise ValueError("Tipo de incidente inválido")
    if reason_code not in _ALLOWED_REASONS:
        raise ValueError("Código de motivo inválido")
    if not is_snapshot_name(file_name):
        raise ValueError("Nome de snapshot inválido")

    event_id = str(uuid4())
    occurred_at = datetime.now(UTC).isoformat()
    destination = None
    if rename_identity is not None:
        if event_type != "rejected" or entry_identity is None:
            raise ValueError("Plano de quarentena inválido")
        destination = f"{file_name}.{UUID(event_id).hex}.invalid"

    with closing(_connect(state_directory)) as connection, connection:
        connection.execute(
            """
            INSERT INTO incidents (
                event_id, occurred_at, event_type, file_name,
                reason_code, quarantine_status,
                resolution_status, resolved_at, entry_identity,
                rename_identity, destination
            ) VALUES (?, ?, ?, ?, ?, ?, 'pending', NULL, ?, ?, ?)
            ON CONFLICT(file_name, entry_identity, event_type) DO NOTHING
            """,
            (
                event_id,
                occurred_at,
                event_type,
                file_name,
                reason_code,
                "pending" if event_type == "rejected" else "not_applicable",
                entry_identity,
                rename_identity,
                destination,
            ),
        )

        if entry_identity is not None:
            event_id = connection.execute(
                "SELECT event_id FROM incidents "
                "WHERE file_name = ? AND entry_identity = ? AND event_type = ?",
                (file_name, entry_identity, event_type),
            ).fetchone()[0]
        return event_id


def list_pending_incidents(state_directory):
    """Lista ocorrências pendentes de análise."""
    return _list_pending(state_directory)


def pending_quarantines(state_directory):
    return _list_pending(state_directory, existing_only=True, quarantine_only=True)


def quarantine_plan(state_directory, event_id):
    with closing(_connect(state_directory)) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            """
            SELECT event_id, entry_identity, rename_identity, destination
            FROM incidents
            WHERE event_id = ? AND quarantine_status = 'pending'
              AND resolution_status = 'pending' AND destination IS NOT NULL
            """,
            (event_id,),
        ).fetchone()
        if row is None:
            raise ValueError("Intenção de quarentena não está pendente")
        return dict(row)


def _list_pending(state_directory, *, existing_only=False, quarantine_only=False):
    connection = _connect(state_directory, existing_only=existing_only)
    if connection is None:
        return []
    with closing(connection):
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            """
            SELECT event_id, occurred_at, event_type,
                   file_name, reason_code,
                   quarantine_status, resolution_status, resolved_at,
                   entry_identity, rename_identity, destination
            FROM incidents
            WHERE resolution_status = 'pending'
              AND (? = 0 OR (quarantine_status = 'pending' AND destination IS NOT NULL))
            ORDER BY occurred_at, event_id
            """,
            (quarantine_only,),
        ).fetchall()

    return [dict(row) for row in rows]


def confirm_quarantine(state_directory, *, event_id, rename_identity=None):
    """Confirma com evidência do receptor, ou manualmente para registros legados."""
    if not isinstance(event_id, str):
        raise TypeError("Identificador de incidente inválido")

    try:
        if str(UUID(event_id)) != event_id:
            raise ValueError
    except ValueError as exc:
        raise ValueError("Identificador de incidente inválido") from exc

    with closing(_connect(state_directory)) as connection, connection:
        cursor = connection.execute(
            """
            UPDATE incidents
            SET quarantine_status = 'confirmed'
            WHERE event_id = ?
              AND event_type = 'rejected'
              AND quarantine_status = 'pending'
              AND resolution_status = 'pending'
              AND rename_identity IS ?
            """,
            (event_id, rename_identity),
        )

        if cursor.rowcount != 1:
            raise ValueError(
                "Incidente inexistente ou transição de quarentena inválida"
            )
