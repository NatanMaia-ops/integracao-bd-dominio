"""Histórico privado de incidentes do receptor."""

import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from hashlib import file_digest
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
_SCHEMA_VERSION = 2
_DATABASE = "incidents.sqlite3"
_MARKER = "incidents.initialized"
_MANIFEST = "manifest.json"
_BUNDLE_NAME = re.compile(r"incidents-[0-9a-f]{32}")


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

    return state / _DATABASE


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


def _checked_database(path):
    before = _check_file(path)
    journal = _check_auxiliaries(path)
    if before is None and journal is not None:
        raise ValueError("Journal de incidentes sem banco correspondente")
    return before


def _open_database(path, before, *, readonly=False):
    state = path.parent.lstat()
    mode = "ro" if readonly else "rw"
    connection = sqlite3.connect(path.as_uri() + f"?mode={mode}", uri=True)
    try:
        _database_path(path.parent)
        after = _check_file(path)
        if (
            not os.path.samestat(state, path.parent.lstat())
            or after is None
            or not os.path.samestat(before, after)
        ):
            raise ValueError("Banco de incidentes substituído durante abertura")
        _check_auxiliaries(path)
        if connection.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
            raise ValueError("Modo de journal do histórico incompatível")
        if not readonly:
            connection.execute("PRAGMA synchronous = EXTRA")
    except BaseException:
        connection.close()
        raise
    return connection


def _uuid(value):
    if isinstance(value, str):
        try:
            if str(UUID(value)) == value:
                return value
        except ValueError:
            pass
    raise ValueError("Identidade do histórico inválida")


def _read_private_json(path):
    before = _check_file(path)
    if before is None or before.st_size > 4096:
        raise ValueError("Metadados do histórico ausentes ou inválidos")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags | getattr(os, "O_BINARY", 0)), "rb") as stream:
        if not os.path.samestat(before, os.fstat(stream.fileno())):
            raise ValueError("Metadados do histórico substituídos")
        raw = stream.read(4097)
    if len(raw) > 4096:
        raise ValueError("Metadados do histórico inválidos")
    try:
        return json.loads(raw, object_pairs_hook=_unique_fields)
    except (UnicodeError, RecursionError) as error:
        raise ValueError("Metadados do histórico inválidos") from error


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Metadados do histórico com campos duplicados")
    return fields


def _marker_identity(path):
    marker = _read_private_json(path)
    if (
        not isinstance(marker, dict)
        or set(marker) != {"format_version", "history_id"}
        or type(marker["format_version"]) is not int
        or marker["format_version"] != 1
    ):
        raise ValueError("Marcador do histórico inválido")
    return _uuid(marker["history_id"])


def _columns(connection, table):
    return [row[1] for row in connection.execute(f"PRAGMA table_info({table})")]


def _version(connection):
    return connection.execute("PRAGMA user_version").fetchone()[0]


def _validate_plans(connection):
    if _columns(connection, "incidents") != [*_LEGACY_COLUMNS, *_PLAN_COLUMNS]:
        raise ValueError("Esquema do histórico de incidentes incompatível")
    indexes = {
        row[1]
        for row in connection.execute("PRAGMA index_list(incidents)")
        if row[2] and not row[4]
    }
    for name, columns in (
        ("incident_entry", ["file_name", "entry_identity", "event_type"]),
        ("incident_destination", ["destination"]),
    ):
        actual = [row[2] for row in connection.execute(f"PRAGMA index_info({name})")]
        if name not in indexes or actual != columns:
            raise ValueError("Índice do histórico de incidentes incompatível")


def _history_identity(connection):
    if _version(connection) != _SCHEMA_VERSION:
        raise ValueError("Versão do histórico de incidentes incompatível")
    _validate_plans(connection)
    if _columns(connection, "incident_history_meta") != ["singleton", "history_id"]:
        raise ValueError("Vínculo do histórico ausente ou inválido")
    rows = connection.execute(
        "SELECT singleton, history_id FROM incident_history_meta LIMIT 2"
    ).fetchall()
    if len(rows) != 1 or rows[0][0] != 1:
        raise ValueError("Vínculo do histórico ausente ou inválido")
    return _uuid(rows[0][1])


def _connect(state_directory):
    path = _database_path(state_directory)
    before = _checked_database(path)
    if before is None:
        raise ValueError(
            "Banco de incidentes ausente; provisionamento ou recuperação exigidos"
        )
    identity = _marker_identity(path.with_name(_MARKER))
    connection = _open_database(path, before)
    try:
        if _history_identity(connection) != identity:
            raise ValueError("Identidade do banco diverge do marcador de incidentes")
    except BaseException:
        connection.close()
        raise
    return connection


def _migrate(connection, *, new):
    version = _version(connection)
    columns = _columns(connection, "incidents")
    if new:
        if version != 0 or columns:
            raise ValueError("Histórico novo deve estar vazio")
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
            "CREATE UNIQUE INDEX incident_entry ON incidents(file_name, entry_identity, event_type)"
        )
        connection.execute(
            "CREATE UNIQUE INDEX incident_destination ON incidents(destination)"
        )
    elif version != 1:
        raise ValueError("Esquema legado do histórico incompatível")
    _validate_plans(connection)
    identity = str(uuid4())
    connection.execute(
        """CREATE TABLE incident_history_meta (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), history_id TEXT NOT NULL
        )"""
    )
    connection.execute("INSERT INTO incident_history_meta VALUES (1, ?)", (identity,))
    connection.execute("PRAGMA user_version = 2")
    return identity


def _integrity(connection):
    if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("Integridade do histórico inválida")


@contextmanager
def _temporary(directory):
    with tempfile.NamedTemporaryFile(
        dir=directory, prefix=".incidents-", suffix=".tmp", delete=False
    ) as stream:
        path = Path(stream.name)
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


def _publish(temporary, target):
    """Publica um arquivo completo sem substituir outro existente."""
    with temporary.open("r+b") as stream:
        os.fsync(stream.fileno())
    if os.name == "nt":
        os.rename(temporary, target)
    else:
        os.link(temporary, target)
        temporary.unlink()
        _sync_directory(target.parent)


def _sync_directory(directory):
    if os.name != "nt":
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _publish_json(path, data):
    with _temporary(path.parent) as temporary:
        temporary.write_text(json.dumps(data), encoding="utf-8")
        _publish(temporary, path)


def _publish_marker(path, identity):
    _publish_json(path, {"format_version": 1, "history_id": identity})


def initialize_history(state_directory):
    """Provisiona um diretório novo. O chamador mantém o lock do receptor."""
    path = _database_path(state_directory)
    marker = path.with_name(_MARKER)
    if _checked_database(path) is not None or _entry(marker) is not None:
        raise ValueError("O histórico já tem artefatos; inicialização recusada")
    if any(
        _entry(path.with_name(name)) is not None
        for name in (".quarantine", "receiver.status.json")
    ):
        raise ValueError("Há vestígios do receptor; inspecione antes de inicializar")
    with _temporary(path.parent) as temporary:
        with closing(_open_database(temporary, temporary.lstat())) as connection:
            connection.execute("BEGIN IMMEDIATE")
            with connection:
                identity = _migrate(connection, new=True)
        _publish(temporary, path)
    _publish_marker(marker, identity)
    return identity


def adopt_history(state_directory, *, offline_confirmed=False, resume_identity=None):
    """Adota esquema legado ou conclui provisionamento atestado pelo operador."""
    if not offline_confirmed:
        raise ValueError("Adoção requer parada confirmada e evidências preservadas")
    path = _database_path(state_directory)
    marker = path.with_name(_MARKER)
    before = _checked_database(path)
    if before is None or _entry(marker) is not None:
        raise ValueError("Adoção requer banco existente e marcador ausente")
    with closing(_open_database(path, before)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        with connection:
            _integrity(connection)
            if resume_identity is not None:
                identity = _history_identity(connection)
                if identity != _uuid(resume_identity):
                    raise ValueError("Identidade da retomada diverge do histórico")
            else:
                identity = _migrate(connection, new=False)
    _publish_marker(marker, identity)
    return identity


def _digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _verify_copy(path, identity):
    before = _checked_database(path)
    if before is None or _check_auxiliaries(path) is not None:
        raise ValueError("Cópia de incidentes ausente ou com journal")
    with closing(_open_database(path, before, readonly=True)) as connection:
        _integrity(connection)
        if _history_identity(connection) != identity:
            raise ValueError("Identidade da cópia de incidentes incompatível")


def backup_history(state_directory, backup_directory):
    """Gera uma cópia SQLite privada. O manifesto é publicado por último."""
    with closing(_connect(state_directory)) as original:
        identity = _history_identity(original)
        root = _database_path(backup_directory).parent
        bundle = root / f"incidents-{uuid4().hex}"
        bundle.mkdir(mode=0o700)
        with _temporary(bundle) as temporary:
            with closing(sqlite3.connect(temporary)) as copy:
                original.backup(copy)
            _verify_copy(temporary, identity)
            digest = _digest(temporary)
            _publish(temporary, bundle / _DATABASE)
        _publish_json(
            bundle / _MANIFEST,
            {
                "format_version": 1,
                "schema_version": _SCHEMA_VERSION,
                "history_id": identity,
                "created_at": datetime.now(UTC).isoformat(),
                "sha256": digest,
            },
        )
        _sync_directory(root)
    return bundle


def restore_history(
    state_directory,
    backup_directory,
    bundle_name,
    *,
    history_id,
    offline_confirmed=False,
    reconciled=False,
):
    """Restaura apenas em destino sem banco, após reconciliação autorizada."""
    if not offline_confirmed or not reconciled:
        raise ValueError("Restauração exige parada e reconciliação confirmadas")
    identity = _uuid(history_id)
    if not _BUNDLE_NAME.fullmatch(bundle_name):
        raise ValueError("Nome de conjunto de backup inválido")
    root = _database_path(backup_directory).parent
    source = _database_path(root / bundle_name)
    manifest = _read_private_json(source.with_name(_MANIFEST))
    if (
        not isinstance(manifest, dict)
        or set(manifest)
        != {"format_version", "schema_version", "history_id", "created_at", "sha256"}
        or type(manifest["format_version"]) is not int
        or manifest["format_version"] != 1
        or type(manifest["schema_version"]) is not int
        or manifest["schema_version"] != _SCHEMA_VERSION
        or manifest["history_id"] != identity
        or not isinstance(manifest["created_at"], str)
        or not isinstance(manifest["sha256"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", manifest["sha256"])
    ):
        raise ValueError("Manifesto do histórico incompatível")
    if datetime.fromisoformat(manifest["created_at"]).utcoffset() != UTC.utcoffset(
        None
    ):
        raise ValueError("Data do manifesto deve estar em UTC")
    before = _checked_database(source)
    if before is None or _check_auxiliaries(source) is not None:
        raise ValueError("Banco do conjunto ausente ou com journal")

    path = _database_path(state_directory)
    marker = path.with_name(_MARKER)
    if _checked_database(path) is not None:
        raise ValueError("Preserve o banco atual fora do destino antes de restaurar")
    marker_absent = _entry(marker) is None
    if not marker_absent and _marker_identity(marker) != identity:
        raise ValueError("Marcador existente diverge do backup")
    with _temporary(path.parent) as temporary:
        flags = (
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        )
        with (
            os.fdopen(
                os.open(source, flags | getattr(os, "O_BINARY", 0)), "rb"
            ) as original,
            temporary.open("wb") as target,
        ):
            if not os.path.samestat(before, os.fstat(original.fileno())):
                raise ValueError("Banco do conjunto foi substituído")
            shutil.copyfileobj(original, target)
        if _digest(temporary) != manifest["sha256"]:
            raise ValueError("SHA-256 da cópia de incidentes diverge do manifesto")
        _verify_copy(temporary, identity)
        _publish(temporary, path)
    if marker_absent:
        _publish_marker(marker, identity)
    with closing(_connect(state_directory)):
        pass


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
    return _list_pending(state_directory, quarantine_only=True)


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


def _list_pending(state_directory, *, quarantine_only=False):
    with closing(_connect(state_directory)) as connection:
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
