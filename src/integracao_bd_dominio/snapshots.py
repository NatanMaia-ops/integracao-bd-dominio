"""Contrato versionado e armazenamento transacional de snapshots."""

import argparse
import json
import os
import sqlite3
import stat
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID

from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio.report_rules import FUNCTIONAL_STATUSES

VERSION = 1
TABLES = {
    "companies": (("codi_emp",), {"codi_emp": int, "nome_emp": str}),
    "employees": (
        ("codi_emp", "i_empregados"),
        {
            "codi_emp": int,
            "i_empregados": int,
            "i_filiais": int,
            "nome": str,
            "situacao_funcional": str,
        },
    ),
    "vacations": (
        ("codi_emp", "i_empregados", "i_ferias_aquisitivos"),
        {
            "codi_emp": int,
            "i_empregados": int,
            "i_ferias_aquisitivos": int,
            "data_inicio": str,
            "data_fim": str,
            "limite_para_gozo": str,
        },
    ),
    "certificates": (
        ("codi_emp", "i_empregados", "i_atestado_ocupacional"),
        {
            "codi_emp": int,
            "i_empregados": int,
            "i_atestado_ocupacional": int,
            "data": str,
            "tipo": str,
            "data_vencimento": str,
        },
    ),
}
OPTIONAL = {
    "employees": {"situacao_funcional"},
    "vacations": {"data_inicio", "data_fim", "limite_para_gozo"},
    "certificates": {"data", "tipo", "data_vencimento"},
}
DATE_FIELDS = {"data_inicio", "data_fim", "limite_para_gozo", "data", "data_vencimento"}
EXTRA_FIELDS = {
    "vacations": {
        "situacao": (str, int),
        "dias_direito": (int, float),
        "dias_gozados": (int, float),
        "dias_abono": (int, float),
    },
}


def _timestamp(value):
    if type(value) is not str:
        raise ValueError("Data de geração inválida")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise ValueError("Data de geração inválida") from error
    if parsed.tzinfo is None:
        raise ValueError("Data de geração exige fuso horário")
    return parsed


def timestamp_is_future(value):
    return _timestamp(value).astimezone(UTC) > datetime.now(UTC) + timedelta(
        seconds=data_limits().future_seconds
    )


def validate_snapshot(snapshot):
    limits = data_limits()
    if type(snapshot) is not dict or set(snapshot) != {
        "snapshot_id",
        "version",
        "generated_at",
        *TABLES,
    }:
        raise ValueError("Estrutura do snapshot inválida")
    if type(snapshot["version"]) is not int or snapshot["version"] != VERSION:
        raise ValueError("Versão do contrato incompatível")
    if type(snapshot["snapshot_id"]) is not str or len(snapshot["snapshot_id"]) > 64:
        raise ValueError("Identificador do snapshot inválido")
    try:
        UUID(snapshot["snapshot_id"])
    except (TypeError, ValueError) as error:
        raise ValueError("Identificador do snapshot inválido") from error
    if type(snapshot["generated_at"]) is not str or len(snapshot["generated_at"]) > 64:
        raise ValueError("Data de geração excessiva")
    if timestamp_is_future(snapshot["generated_at"]):
        raise ValueError("Horário futuro: verificar relógios da origem e do receptor")
    identities = {}
    for table, (key, required) in TABLES.items():
        rows = snapshot[table]
        if type(rows) is not list:
            raise ValueError(f"Estrutura inválida: {table}")
        if len(rows) > getattr(limits, table):
            raise ValueError(f"Limite de registros excedido: {table}")
        seen = set()
        for row in rows:
            if (
                type(row) is not dict
                or not set(required) <= set(row)
                or set(row) - set(required) - set(EXTRA_FIELDS.get(table, {}))
            ):
                raise ValueError(f"Estrutura inválida: {table}")
            for field, expected_type in required.items():
                value = row[field]
                if value is None and field in OPTIONAL.get(table, set()):
                    continue
                if type(value) is not expected_type and not (
                    table == "certificates" and field == "tipo" and type(value) is int
                ):
                    raise ValueError(f"Tipo inválido: {table}.{field}")
                if type(value) is str and len(value) > limits.text_chars:
                    raise ValueError(f"Texto excessivo: {table}.{field}")
                if field in DATE_FIELDS:
                    try:
                        date.fromisoformat(value)
                    except ValueError as error:
                        raise ValueError(f"Data inválida: {table}.{field}") from error
            identity = tuple(row[field] for field in key)
            for field, allowed_types in EXTRA_FIELDS.get(table, {}).items():
                if (
                    field in row
                    and row[field] is not None
                    and type(row[field]) not in allowed_types
                ):
                    raise ValueError(f"Tipo inválido: {table}.{field}")
                if type(row.get(field)) is str and len(row[field]) > limits.text_chars:
                    raise ValueError(f"Texto excessivo: {table}.{field}")
            if identity in seen:
                raise ValueError(f"Identidade duplicada: {table}")
            seen.add(identity)
        identities[table] = seen
    for row in snapshot["employees"]:
        if (row["codi_emp"],) not in identities["companies"]:
            raise ValueError("Funcionário sem empresa")
        if (
            row["situacao_funcional"] is not None
            and row["situacao_funcional"] not in FUNCTIONAL_STATUSES
        ):
            raise ValueError("Situação funcional ainda não validada")
    for table in ("vacations", "certificates"):
        for row in snapshot[table]:
            if (row["codi_emp"], row["i_empregados"]) not in identities["employees"]:
                raise ValueError(f"Registro sem funcionário: {table}")
    try:
        size = len(
            json.dumps(snapshot, ensure_ascii=False, allow_nan=False).encode("utf-8")
        )
    except (TypeError, ValueError) as error:
        raise ValueError("Conteúdo do snapshot inválido") from error
    if size > limits.snapshot_bytes:
        raise ValueError("Tamanho do snapshot excedido")
    return snapshot


def read_snapshot_file(path):
    """Lê no máximo o limite configurado, antes de interpretar o JSON."""
    limit = data_limits().snapshot_bytes
    with Path(path).open("rb") as stream:
        if os.fstat(stream.fileno()).st_size > limit:
            raise ValueError("Tamanho do snapshot excedido")
        content = stream.read(limit + 1)
    if len(content) > limit:
        raise ValueError("Tamanho do snapshot excedido")
    return validate_snapshot(json.loads(content))


def database_path(value):
    raw_path = Path(value).expanduser()
    if not raw_path.is_absolute():
        raise ValueError("Caminho absoluto do SQLite é obrigatório")
    path = raw_path.resolve()
    project = Path(__file__).resolve().parents[2]
    if not path.is_absolute() or path == project or project in path.parents:
        raise ValueError("SQLite deve ficar fora do repositório")
    return path


def _open(path):
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    return connection


def _open_readonly(path):
    uri = Path(path).as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    return connection


_UNSET_GID = object()


def _sqlite_read_gid():
    """Valida a configuração antes de iniciar uma importação/restauração."""
    if os.name == "nt":
        return None
    value = os.environ.get("IBD_SQLITE_READ_GID")
    if value is None:
        return None
    if len(value) > 10 or not value.isascii() or not value.isdecimal():
        raise ValueError("IBD_SQLITE_READ_GID deve ser um GID decimal positivo")
    gid = int(value)
    if not 0 < gid < 2**32 - 1:
        raise ValueError("IBD_SQLITE_READ_GID fora do intervalo permitido")
    import grp

    try:
        grp.getgrgid(gid)
    except KeyError as error:
        raise ValueError("IBD_SQLITE_READ_GID não identifica um grupo") from error
    return gid


def apply_sqlite_permissions(path, *, read_gid=_UNSET_GID):
    """Restringe o SQLite antes de mudar grupo; backups não usam esta política."""
    if os.name == "nt":
        return
    gid = _sqlite_read_gid()
    if read_gid is not _UNSET_GID and read_gid != gid:
        raise ValueError("IBD_SQLITE_READ_GID mudou durante a operação")
    path = Path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("SQLite deve ser arquivo regular")
    if gid is None:
        path.chmod(0o600)
        return
    if info.st_gid == gid and stat.S_IMODE(info.st_mode) == 0o640:
        return
    path.chmod(0o600)
    if info.st_gid != gid:
        os.chown(path, -1, gid)
    path.chmod(0o640)


def import_snapshot(path, snapshot, *, allow_empty=False, authorization_reason=None):
    validate_snapshot(snapshot)
    db_path = database_path(path)
    read_gid = _sqlite_read_gid()
    if not db_path.parent.is_dir():
        raise ValueError("Diretório do SQLite não existe")
    if os.name != "nt":
        try:
            descriptor = os.open(db_path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(descriptor)
    connection = _open(db_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS snapshot_meta (snapshot_id TEXT PRIMARY KEY, version INTEGER NOT NULL, generated_at TEXT NOT NULL, imported_at TEXT NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE IF NOT EXISTS snapshot_rows (kind TEXT NOT NULL, key TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(kind, key))"
        )
        connection.execute(
            "CREATE TABLE IF NOT EXISTS import_audit (snapshot_id TEXT NOT NULL, reason TEXT NOT NULL, authorized_at TEXT NOT NULL)"
        )
        prior = connection.execute(
            "SELECT snapshot_id, generated_at, imported_at FROM snapshot_meta LIMIT 1"
        ).fetchone()
        if prior is not None and prior["snapshot_id"] == snapshot["snapshot_id"]:
            existing = {
                table: [
                    json.loads(row[0])
                    for row in connection.execute(
                        "SELECT payload FROM snapshot_rows WHERE kind = ? ORDER BY key",
                        (table,),
                    )
                ]
                for table in TABLES
            }
            if prior["generated_at"] != snapshot["generated_at"] or any(
                sorted(existing[table], key=lambda row: json.dumps(row, sort_keys=True))
                != sorted(
                    snapshot[table], key=lambda row: json.dumps(row, sort_keys=True)
                )
                for table in TABLES
            ):
                raise ValueError(
                    "Identificador de snapshot reutilizado com conteúdo diferente"
                )
            connection.commit()
            return False
        if prior is not None:
            if timestamp_is_future(prior["generated_at"]):
                recovery_floor = _timestamp(prior["imported_at"]) - timedelta(
                    seconds=data_limits().future_seconds
                )
                if _timestamp(snapshot["generated_at"]) < recovery_floor:
                    raise ValueError("Snapshot antigo para recuperação de relógio")
                connection.execute(
                    "INSERT INTO import_audit VALUES (?, ?, ?)",
                    (
                        snapshot["snapshot_id"],
                        "Substituição de timestamp futuro inválido",
                        datetime.now(UTC).isoformat(),
                    ),
                )
            elif _timestamp(snapshot["generated_at"]) <= _timestamp(
                prior["generated_at"]
            ):
                raise ValueError("Snapshot mais antigo que o último conjunto válido")
        was_nonempty = (
            prior is not None
            and connection.execute("SELECT 1 FROM snapshot_rows LIMIT 1").fetchone()
            is not None
        )
        is_empty = all(not snapshot[table] for table in TABLES)
        if was_nonempty and is_empty:
            if (
                not allow_empty
                or not isinstance(authorization_reason, str)
                or not authorization_reason.strip()
            ):
                raise ValueError(
                    "Substituição por snapshot vazio exige autorização auditável"
                )
            connection.execute(
                "INSERT INTO import_audit VALUES (?, ?, ?)",
                (
                    snapshot["snapshot_id"],
                    authorization_reason.strip(),
                    datetime.now(UTC).isoformat(),
                ),
            )
        connection.execute("DELETE FROM snapshot_rows")
        connection.execute("DELETE FROM snapshot_meta")
        for table, (key_fields, _) in TABLES.items():
            connection.executemany(
                "INSERT INTO snapshot_rows(kind, key, payload) VALUES (?, ?, ?)",
                (
                    (
                        table,
                        json.dumps([row[field] for field in key_fields]),
                        json.dumps(row, ensure_ascii=False),
                    )
                    for row in snapshot[table]
                ),
            )
        connection.execute(
            "INSERT INTO snapshot_meta VALUES (?, ?, ?, ?)",
            (
                snapshot["snapshot_id"],
                VERSION,
                snapshot["generated_at"],
                datetime.now(UTC).isoformat(),
            ),
        )
        connection.commit()
        apply_sqlite_permissions(db_path, read_gid=read_gid)
        return True
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def load_snapshot(path):
    db_path = database_path(path)
    if not db_path.is_file():
        return None
    connection = _open_readonly(db_path)
    try:
        connection.execute("BEGIN")
        meta = connection.execute(
            "SELECT snapshot_id, version, generated_at, imported_at FROM snapshot_meta LIMIT 1"
        ).fetchone()
        if meta is None:
            return None
        result = dict(meta)
        for table in TABLES:
            result[table] = [
                json.loads(row[0])
                for row in connection.execute(
                    "SELECT payload FROM snapshot_rows WHERE kind = ? ORDER BY key",
                    (table,),
                )
            ]
        return result
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(
        description="Importa snapshot validado para SQLite"
    )
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--database", required=True)
    parser.add_argument("--allow-empty", action="store_true")
    parser.add_argument("--reason")
    args = parser.parse_args()
    try:
        data = read_snapshot_file(args.snapshot)
        changed = import_snapshot(
            args.database,
            data,
            allow_empty=args.allow_empty,
            authorization_reason=args.reason,
        )
    except (ValueError, OSError, sqlite3.Error, RecursionError):
        parser.exit(1, "Importação rejeitada; dados anteriores preservados.\n")
    print("Importação concluída." if changed else "Snapshot já importado.")


if __name__ == "__main__":
    main()
