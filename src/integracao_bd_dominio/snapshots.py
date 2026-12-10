"""Contrato versionado e armazenamento transacional de snapshots."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import stat
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID

from integracao_bd_dominio.company_identity import is_valid_cnpj
from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio.report_rules import FUNCTIONAL_STATUSES

VERSION = 1
ASO_SOURCES_V3 = frozenset({"atestados_ocupacionais", "monitoramento_saude"})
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
    "companies": {"cnpj": (str,)},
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


def validate_snapshot(snapshot, *, allow_v3=False):
    limits = data_limits()
    if type(snapshot) is not dict:
        raise ValueError("Estrutura do snapshot inválida")
    version = snapshot.get("version")
    if type(version) is not int or version not in ((1, 2, 3) if allow_v3 is True else (1, 2)):
        raise ValueError("Versão do contrato incompatível")
    fields = {
        "snapshot_id",
        "version",
        "generated_at",
        *TABLES,
    }
    if version == 3:
        fields.add("fonte_aso")
    if set(snapshot) != fields:
        raise ValueError("Estrutura do snapshot inválida")
    if version == 3 and (type(snapshot["fonte_aso"]) is not str or snapshot["fonte_aso"] not in ASO_SOURCES_V3):
        raise ValueError("Fonte de ASO inválida")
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
        if version == 3 and table == "certificates":
            key = ("codi_emp", "i_empregados", "fonte_aso", "id_aso_origem")
            required = {"codi_emp": int, "i_empregados": int, "fonte_aso": str,
                        "id_aso_origem": int, "data": str, "tipo": str, "data_vencimento": str}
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
            if table == "companies" and "cnpj" in row and (version != 3 or not is_valid_cnpj(row["cnpj"])):
                raise ValueError("Tipo inválido: companies.cnpj")
            identity = tuple(row[field] for field in key)
            if version == 3 and table == "certificates" and row["fonte_aso"] != snapshot["fonte_aso"]:
                raise ValueError("Fonte de ASO divergente")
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
            and row["situacao_funcional"] not in (
                FUNCTIONAL_STATUSES | {"ferias"} if snapshot["version"] in (2, 3) else FUNCTIONAL_STATUSES
            )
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


def read_snapshot_file(path, *, allow_v3=False):
    """Lê no máximo o limite configurado, antes de interpretar o JSON."""
    limit = data_limits().snapshot_bytes
    with Path(path).open("rb") as stream:
        if os.fstat(stream.fileno()).st_size > limit:
            raise ValueError("Tamanho do snapshot excedido")
        content = stream.read(limit + 1)
    if len(content) > limit:
        raise ValueError("Tamanho do snapshot excedido")
    return validate_snapshot(json.loads(content), allow_v3=allow_v3)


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


def recorded_sha256(path, snapshot_id):
    """Hash verificado registrado para o UUID, ou None; consulta somente leitura."""
    db_path = database_path(path)
    if not db_path.is_file():
        return None
    connection = _open_readonly(db_path)
    try:
        if connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'snapshot_integrity'"
        ).fetchone() is None:
            return None
        row = connection.execute(
            "SELECT sha256 FROM snapshot_integrity WHERE snapshot_id = ?", (snapshot_id,)
        ).fetchone()
        return row["sha256"] if row is not None else None
    finally:
        connection.close()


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


_LOADED_EXTRAS = ("imported_at", "local_import_failure_at", "company_state")


class SnapshotRejected(ValueError):
    """Recusa atribuível ao conteúdo do snapshot, não ao ambiente do receptor."""

    def __init__(self, message, reason):
        super().__init__(message)
        self.reason = reason


def _stored_v3_source(connection):
    if connection.execute("SELECT 1 FROM snapshot_rows WHERE kind NOT IN (?, ?, ?, ?, ?) LIMIT 1",
                          ("companies", "employees", "vacations", "certificates", "__snapshot_envelope_v3__")).fetchone():
        raise ValueError("Metadados v3 incompatíveis")
    rows = connection.execute("SELECT key, payload FROM snapshot_rows WHERE kind = ?", ("__snapshot_envelope_v3__",)).fetchall()
    if len(rows) != 1 or rows[0][0] != "fonte_aso":
        raise ValueError("Proveniência v3 indisponível")
    try:
        envelope = json.loads(rows[0][1])
        if type(envelope) is not dict or set(envelope) != {"fonte_aso"} or type(envelope["fonte_aso"]) is not str or envelope["fonte_aso"] not in ASO_SOURCES_V3:
            raise ValueError
        source = envelope["fonte_aso"]
        for key, payload in connection.execute("SELECT key, payload FROM snapshot_rows WHERE kind = ?", ("certificates",)):
            item = json.loads(payload)
            if item["fonte_aso"] != source or key != json.dumps([item["codi_emp"], item["i_empregados"], source, item["id_aso_origem"]]):
                raise ValueError
    except (ValueError, TypeError, KeyError):
        raise ValueError("Proveniência v3 inconsistente") from None
    return source


def import_snapshot(path, snapshot, *, allow_empty=False, authorization_reason=None,
                    verified_sha256=None, allow_v3=False):
    try:
        validate_snapshot(snapshot, allow_v3=allow_v3)
    except ValueError as error:
        raise SnapshotRejected(str(error), "invalid_snapshot") from None
    if verified_sha256 is not None and (
        type(verified_sha256) is not str
        or not re.fullmatch(r"[0-9a-f]{64}", verified_sha256)
    ):
        raise ValueError("Hash verificado inválido")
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
        connection.execute("CREATE TABLE IF NOT EXISTS receiver_update_failure (id INTEGER PRIMARY KEY CHECK(id=1), failed_at TEXT NOT NULL)")
        prior = connection.execute(
            "SELECT snapshot_id, version, generated_at, imported_at FROM snapshot_meta LIMIT 1"
        ).fetchone()
        if prior is None and snapshot["version"] == 3 and connection.execute("SELECT 1 FROM snapshot_rows LIMIT 1").fetchone():
            raise ValueError("Dados sem metadados de snapshot")
        if verified_sha256 is not None:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS snapshot_integrity "
                "(snapshot_id TEXT PRIMARY KEY, sha256 TEXT NOT NULL)"
            )
            previous_hash = connection.execute(
                "SELECT sha256 FROM snapshot_integrity WHERE snapshot_id = ?",
                (snapshot["snapshot_id"],),
            ).fetchone()
            if previous_hash is not None and previous_hash["sha256"] != verified_sha256:
                raise SnapshotRejected(
                    "Identificador de snapshot reutilizado com bytes diferentes",
                    "uuid_hash_conflict",
                )
            if previous_hash is None and prior is not None and prior["snapshot_id"] == snapshot["snapshot_id"]:
                raise SnapshotRejected(
                    "Hash do snapshot histórico não comprovado", "unproven_history_hash"
                )
            connection.execute(
                "INSERT OR IGNORE INTO snapshot_integrity(snapshot_id, sha256) VALUES (?, ?)",
                (snapshot["snapshot_id"], verified_sha256),
            )
        if prior is not None and prior["version"] != snapshot["version"]:
            raise ValueError("Versão diferente exige SQLite separado; snapshot anterior preservado")
        if prior is not None and prior["version"] == 3 and _stored_v3_source(connection) != snapshot["fonte_aso"]:
            raise ValueError("Fonte diferente exige SQLite separado")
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
                raise SnapshotRejected(
                    "Identificador de snapshot reutilizado com conteúdo diferente",
                    "uuid_content_conflict",
                )
            connection.commit()
            return False
        if prior is not None:
            if timestamp_is_future(prior["generated_at"]):
                recovery_floor = _timestamp(prior["imported_at"]) - timedelta(
                    seconds=data_limits().future_seconds
                )
                if _timestamp(snapshot["generated_at"]) < recovery_floor:
                    raise SnapshotRejected(
                        "Snapshot antigo para recuperação de relógio", "stale_snapshot"
                    )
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
                raise SnapshotRejected(
                    "Snapshot mais antigo que o último conjunto válido", "stale_snapshot"
                )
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
                raise SnapshotRejected(
                    "Substituição por snapshot vazio exige autorização auditável",
                    "empty_replacement_unauthorized",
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
            if snapshot["version"] == 3 and table == "certificates":
                key_fields = ("codi_emp", "i_empregados", "fonte_aso", "id_aso_origem")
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
        if snapshot["version"] == 3:
            connection.execute("INSERT INTO snapshot_rows(kind, key, payload) VALUES (?, ?, ?)",
                               ("__snapshot_envelope_v3__", "fonte_aso", json.dumps({"fonte_aso": snapshot["fonte_aso"]})))
        connection.execute(
            "INSERT INTO snapshot_meta VALUES (?, ?, ?, ?)",
            (
                snapshot["snapshot_id"],
                snapshot["version"],
                snapshot["generated_at"],
                datetime.now(UTC).isoformat(),
            ),
        )
        connection.execute("DELETE FROM receiver_update_failure")
        apply_sqlite_permissions(db_path, read_gid=read_gid)
        connection.commit()
        return True
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


_COMPANY_STATE_DDL = (
    "CREATE TABLE IF NOT EXISTS company_state (codi_emp INTEGER PRIMARY KEY, snapshot_id TEXT NOT NULL, "
    "generated_at TEXT NOT NULL, imported_at TEXT NOT NULL)"
)


def _row_key(table, row, version):
    key_fields = TABLES[table][0]
    if version == 3 and table == "certificates":
        key_fields = ("codi_emp", "i_empregados", "fonte_aso", "id_aso_origem")
    return json.dumps([row[field] for field in key_fields])


def _company_digest(rows_by_table):
    """Hash canônico das linhas de uma empresa (independe de ordem e de identificador)."""
    encoded = json.dumps(
        {table: sorted(rows_by_table[table], key=lambda row: json.dumps(row, sort_keys=True))
         for table in TABLES},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def import_company_snapshot(path, snapshot, *, authorized_companies, verified_sha256, allow_v3=True):
    """Importa por empresa: substitui só as empresas do snapshot e preserva as demais.

    O escopo autorizado vem da configuração do receptor, não do remetente. Cada empresa
    mantém data própria (company_state); snapshot antigo para a empresa é ignorado, mesma
    data com conteúdo diferente é conflito e rejeita o snapshot inteiro, sem mutação.
    Retorna True se alguma empresa foi atualizada.
    """
    try:
        validate_snapshot(snapshot, allow_v3=allow_v3)
    except ValueError as error:
        raise SnapshotRejected(str(error), "invalid_snapshot") from None
    if type(verified_sha256) is not str or not re.fullmatch(r"[0-9a-f]{64}", verified_sha256):
        raise ValueError("Hash verificado inválido")
    authorized = frozenset(authorized_companies)
    incoming = {row["codi_emp"] for row in snapshot["companies"]}
    if not incoming or not incoming <= authorized:
        raise SnapshotRejected("Empresa fora do escopo autorizado do receptor", "company_out_of_scope")
    version = snapshot["version"]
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
        connection.execute("CREATE TABLE IF NOT EXISTS receiver_update_failure (id INTEGER PRIMARY KEY CHECK(id=1), failed_at TEXT NOT NULL)")
        connection.execute("CREATE TABLE IF NOT EXISTS snapshot_integrity (snapshot_id TEXT PRIMARY KEY, sha256 TEXT NOT NULL)")
        connection.execute(_COMPANY_STATE_DDL)
        prior = connection.execute(
            "SELECT snapshot_id, version, generated_at, imported_at FROM snapshot_meta LIMIT 1"
        ).fetchone()
        previous_hash = connection.execute(
            "SELECT sha256 FROM snapshot_integrity WHERE snapshot_id = ?", (snapshot["snapshot_id"],)
        ).fetchone()
        if previous_hash is not None:
            if previous_hash["sha256"] != verified_sha256:
                raise SnapshotRejected(
                    "Identificador de snapshot reutilizado com bytes diferentes", "uuid_hash_conflict")
            connection.commit()
            return False
        if prior is None and connection.execute("SELECT 1 FROM snapshot_rows LIMIT 1").fetchone():
            raise ValueError("Dados sem metadados de snapshot")
        if prior is not None and prior["version"] != version:
            raise ValueError("Versão diferente exige SQLite separado; snapshot anterior preservado")
        if prior is not None and version == 3 and _stored_v3_source(connection) != snapshot["fonte_aso"]:
            raise ValueError("Fonte diferente exige SQLite separado")
        stored = {table: {} for table in TABLES}
        for table in TABLES:
            for key, payload in connection.execute(
                    "SELECT key, payload FROM snapshot_rows WHERE kind = ?", (table,)):
                row = json.loads(payload)
                stored[table].setdefault(row["codi_emp"], {})[key] = row
        states = {row["codi_emp"]: row for row in connection.execute(
            "SELECT codi_emp, snapshot_id, generated_at, imported_at FROM company_state")}
        if prior is not None:
            # Migração aditiva: banco de empresa única sem estado por empresa herda a data do snapshot atual.
            for code in sorted({code for code in stored["companies"] if code not in states}):
                connection.execute("INSERT INTO company_state VALUES (?, ?, ?, ?)",
                                   (code, prior["snapshot_id"], prior["generated_at"], prior["imported_at"]))
                states[code] = {"codi_emp": code, "generated_at": prior["generated_at"],
                                "imported_at": prior["imported_at"]}
        candidate_time = _timestamp(snapshot["generated_at"])
        to_apply, stale = [], []
        for code in sorted(incoming):
            new_rows = {table: [row for row in snapshot[table] if row["codi_emp"] == code] for table in TABLES}
            state = states.get(code)
            if state is None:
                to_apply.append((code, new_rows))
                continue
            state_time = _timestamp(state["generated_at"])
            if timestamp_is_future(state["generated_at"]):
                floor = _timestamp(state["imported_at"]) - timedelta(seconds=data_limits().future_seconds)
                is_older = candidate_time < floor
                is_equal = False
            else:
                is_older = candidate_time < state_time
                is_equal = candidate_time == state_time
            if is_older:
                stale.append(code)
            elif is_equal:
                current = {table: list(stored[table].get(code, {}).values()) for table in TABLES}
                if _company_digest(current) != _company_digest(new_rows):
                    raise SnapshotRejected(
                        "Mesma data com conteúdo divergente para a empresa", "company_content_conflict")
            else:
                to_apply.append((code, new_rows))
        connection.execute(
            "INSERT OR IGNORE INTO snapshot_integrity(snapshot_id, sha256) VALUES (?, ?)",
            (snapshot["snapshot_id"], verified_sha256))
        if not to_apply:
            if stale:
                raise SnapshotRejected("Snapshot mais antigo que o último conjunto válido", "stale_snapshot")
            connection.commit()
            return False
        now_text = datetime.now(UTC).isoformat()
        for code, new_rows in to_apply:
            for table in TABLES:
                for key in stored[table].get(code, {}):
                    connection.execute("DELETE FROM snapshot_rows WHERE kind = ? AND key = ?", (table, key))
                connection.executemany(
                    "INSERT INTO snapshot_rows(kind, key, payload) VALUES (?, ?, ?)",
                    ((table, _row_key(table, row, version), json.dumps(row, ensure_ascii=False))
                     for row in new_rows[table]))
            connection.execute(
                "INSERT OR REPLACE INTO company_state VALUES (?, ?, ?, ?)",
                (code, snapshot["snapshot_id"], snapshot["generated_at"], now_text))
        if version == 3:
            connection.execute("INSERT OR IGNORE INTO snapshot_rows(kind, key, payload) VALUES (?, ?, ?)",
                               ("__snapshot_envelope_v3__", "fonte_aso", json.dumps({"fonte_aso": snapshot["fonte_aso"]})))
        if prior is None or candidate_time > _timestamp(prior["generated_at"]) or timestamp_is_future(prior["generated_at"]):
            connection.execute("DELETE FROM snapshot_meta")
            connection.execute("INSERT INTO snapshot_meta VALUES (?, ?, ?, ?)",
                               (snapshot["snapshot_id"], version, snapshot["generated_at"], now_text))
        else:
            connection.execute("UPDATE snapshot_meta SET imported_at = ?", (now_text,))
        connection.execute("DELETE FROM receiver_update_failure")
        apply_sqlite_permissions(db_path, read_gid=read_gid)
        connection.commit()
        return True
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def load_snapshot(path, *, allow_v3=False):
    db_path = database_path(path)
    if not db_path.is_file():
        return None
    connection = _open_readonly(db_path)
    try:
        connection.execute("BEGIN")
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        if not tables:
            return None
        if "snapshot_meta" not in tables:
            raise ValueError("Banco de snapshots inválido")
        meta = connection.execute(
            "SELECT snapshot_id, version, generated_at, imported_at FROM snapshot_meta LIMIT 1"
        ).fetchone()
        if meta is None:
            return None
        if type(meta["version"]) is not int or meta["version"] not in ((1, 2, 3) if allow_v3 is True else (1, 2)):
            raise ValueError("Versão de snapshot incompatível")
        result = dict(meta)
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receiver_update_failure'").fetchone():
            failure = connection.execute("SELECT failed_at FROM receiver_update_failure WHERE id=1").fetchone()
            result["local_import_failure_at"] = failure[0] if failure else None
        for table in TABLES:
            result[table] = [
                json.loads(row[0])
                for row in connection.execute(
                    "SELECT payload FROM snapshot_rows WHERE kind = ? ORDER BY key",
                    (table,),
                )
            ]
        if "company_state" in tables:
            result["company_state"] = [dict(row) for row in connection.execute(
                "SELECT codi_emp, snapshot_id, generated_at, imported_at FROM company_state ORDER BY codi_emp")]
        if meta["version"] == 3:
            result["fonte_aso"] = _stored_v3_source(connection)
            validate_snapshot({key: value for key, value in result.items() if key not in _LOADED_EXTRAS}, allow_v3=True)
        return result
    finally:
        connection.close()


def record_import_failure(path):
    """Registra falha local somente quando já existe snapshot ativo."""
    db_path = database_path(path)
    if not db_path.is_file():
        return False
    connection = _open(db_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        if not connection.execute("SELECT 1 FROM snapshot_meta LIMIT 1").fetchone():
            connection.rollback()
            return False
        connection.execute("CREATE TABLE IF NOT EXISTS receiver_update_failure (id INTEGER PRIMARY KEY CHECK(id=1), failed_at TEXT NOT NULL)")
        connection.execute("INSERT OR REPLACE INTO receiver_update_failure VALUES (1, ?)", (datetime.now(UTC).isoformat(),))
        connection.commit()
        return True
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
        from integracao_bd_dominio.config import snapshot_v3_enabled
        allow_v3 = snapshot_v3_enabled()
        data = read_snapshot_file(args.snapshot, allow_v3=allow_v3)
        changed = import_snapshot(
            args.database,
            data,
            allow_empty=args.allow_empty,
            authorization_reason=args.reason,
            allow_v3=allow_v3,
        )
    except (ValueError, OSError, sqlite3.Error, RecursionError):
        parser.exit(1, "Importação rejeitada; dados anteriores preservados.\n")
    print("Importação concluída." if changed else "Snapshot já importado.")


if __name__ == "__main__":
    main()
