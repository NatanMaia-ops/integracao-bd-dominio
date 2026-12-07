"""Worker e adaptador SQL sintetico somente leitura para a PoC D2.16-B (A1).

Reutiliza sem alteracoes os modulos reais de extracao, consistencia SNAPSHOT,
supervisao Windows e custodia privada NTFS, substituindo apenas o driver ODBC
por uma fonte SQLite temporaria estritamente somente leitura.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import sqlite3
import sys
import time
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

from integracao_bd_dominio.consistent import SA_SQL_ATTR_TXN_ISOLATION, SA_SQL_TXN_SNAPSHOT

_SUPERVISOR_PATH = ROOT / "scripts" / "supervise_sqlanywhere17_metadata.py"

_WRITE_KEYWORDS = re.compile(
    r"\b(?:insert|update|delete|replace|create|drop|alter|attach|detach|pragma|vacuum|reindex|commit)\b",
    re.IGNORECASE,
)

_ALLOWED_SQLITE_ACTIONS = frozenset({
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
    sqlite3.SQLITE_ANALYZE,
})


def create_synthetic_source_db(
    db_path: Path,
    *,
    companies: list[tuple[int, str]],
    branches: list[tuple[int, int, str]],
    employees: list[tuple[int, int, int, str, str, str]],
    absences: list[tuple[int, int, int, str, str | None]],
    vacations: list[tuple[int, int, int, str, str, str, int | float, int | float, int | float, str | int]],
    aso_monitoramento: list[tuple[int, int, int, str, str | int, str | None]],
    aso_atestados: list[tuple[int, int, int, str, str | int, str | None]] = (),
) -> Path:
    """Cria banco SQLite sintetico temporario com o esquema bethadba do MVP."""
    db_path = Path(db_path)
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE geempre (
                codi_emp INTEGER PRIMARY KEY,
                nome_emp TEXT NOT NULL
            );
            CREATE TABLE fofiliais (
                codi_emp INTEGER NOT NULL,
                i_filiais INTEGER NOT NULL,
                nome TEXT NOT NULL,
                PRIMARY KEY (codi_emp, i_filiais)
            );
            CREATE TABLE foempregados (
                codi_emp INTEGER NOT NULL,
                i_empregados INTEGER NOT NULL,
                i_filiais INTEGER NOT NULL,
                nome TEXT NOT NULL,
                matricula TEXT NOT NULL,
                admissao TEXT NOT NULL,
                PRIMARY KEY (codi_emp, i_empregados)
            );
            CREATE TABLE FOAFASTAMENTOS (
                codi_emp INTEGER NOT NULL,
                i_empregados INTEGER NOT NULL,
                I_AFASTAMENTOS INTEGER NOT NULL,
                DATA_REAL TEXT NOT NULL,
                DATA_FIM TEXT
            );
            CREATE TABLE FOFERIAS_AQUISITIVOS (
                CODI_EMP INTEGER NOT NULL,
                I_EMPREGADOS INTEGER NOT NULL,
                I_FERIAS_AQUISITIVOS INTEGER NOT NULL,
                DATA_INICIO TEXT NOT NULL,
                DATA_FIM TEXT NOT NULL,
                LIMITE_PARA_GOZO TEXT NOT NULL,
                DIAS_DIREITO REAL NOT NULL,
                DIAS_GOZADOS REAL NOT NULL,
                DIAS_ABONO REAL NOT NULL,
                SITUACAO TEXT NOT NULL,
                PRIMARY KEY (CODI_EMP, I_EMPREGADOS, I_FERIAS_AQUISITIVOS)
            );
            CREATE TABLE FOMONITORAMENTO_SAUDE_TRABALHADOR (
                CODI_EMP INTEGER NOT NULL,
                I_EMPREGADOS INTEGER NOT NULL,
                SEQUENCIAL INTEGER NOT NULL,
                DATA_ASO TEXT NOT NULL,
                TIPO_ASO TEXT NOT NULL,
                VENCIMENTO_ASO TEXT,
                PRIMARY KEY (CODI_EMP, I_EMPREGADOS, SEQUENCIAL)
            );
            CREATE TABLE FOEMPREGADOS_ATESTADOS_OCUPACIONAIS (
                CODI_EMP INTEGER NOT NULL,
                I_EMPREGADOS INTEGER NOT NULL,
                I_ATESTADO_OCUPACIONAL INTEGER NOT NULL,
                DATA TEXT NOT NULL,
                TIPO TEXT NOT NULL,
                DATA_VENCIMENTO TEXT,
                PRIMARY KEY (CODI_EMP, I_EMPREGADOS, I_ATESTADO_OCUPACIONAL)
            );
            """
        )
        conn.executemany("INSERT INTO geempre (codi_emp, nome_emp) VALUES (?, ?)", companies)
        conn.executemany("INSERT INTO fofiliais (codi_emp, i_filiais, nome) VALUES (?, ?, ?)", branches)
        conn.executemany(
            "INSERT INTO foempregados (codi_emp, i_empregados, i_filiais, nome, matricula, admissao) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            employees,
        )
        conn.executemany(
            "INSERT INTO FOAFASTAMENTOS (codi_emp, i_empregados, I_AFASTAMENTOS, DATA_REAL, DATA_FIM) "
            "VALUES (?, ?, ?, ?, ?)",
            absences,
        )
        conn.executemany(
            "INSERT INTO FOFERIAS_AQUISITIVOS "
            "(CODI_EMP, I_EMPREGADOS, I_FERIAS_AQUISITIVOS, DATA_INICIO, DATA_FIM, LIMITE_PARA_GOZO, "
            "DIAS_DIREITO, DIAS_GOZADOS, DIAS_ABONO, SITUACAO) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            vacations,
        )
        conn.executemany(
            "INSERT INTO FOMONITORAMENTO_SAUDE_TRABALHADOR "
            "(CODI_EMP, I_EMPREGADOS, SEQUENCIAL, DATA_ASO, TIPO_ASO, VENCIMENTO_ASO) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            aso_monitoramento,
        )
        if aso_atestados:
            conn.executemany(
                "INSERT INTO FOEMPREGADOS_ATESTADOS_OCUPACIONAIS "
                "(CODI_EMP, I_EMPREGADOS, I_ATESTADO_OCUPACIONAL, DATA, TIPO, DATA_VENCIMENTO) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                aso_atestados,
            )
        conn.commit()
    finally:
        conn.close()
    return db_path


def _normalize_param(value):
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


class AuditRecorder:
    """Registra eventos cronologicos da extracao sem expor segredos."""

    def __init__(self, audit_path: Path | None):
        self.audit_path = Path(audit_path) if audit_path else None
        self.data = {
            "worker_pid": os.getpid(),
            "events": [],
            "sql_statements": [],
            "dml_ddl_attempts": 0,
            "isolation_set_attrs": [],
            "isolation_checks": 0,
            "rollback_count": 0,
            "closed": False,
            "active_connections": 0,
            "snapshot_id": None,
        }

    def record(self, event: str, **details) -> None:
        entry = {"event": event, **details}
        self.data["events"].append(entry)
        self.flush()

    def flush(self) -> None:
        if self.audit_path is None:
            return
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.audit_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=True, indent=2), encoding="utf-8")
        os.replace(tmp, self.audit_path)


class SyntheticReadOnlyCursor:
    """Cursor DB-API somente leitura apoiado em SQLite com authorizer restrito."""

    def __init__(self, connection: SyntheticReadOnlyConnection):
        self.connection = connection
        self._inner = connection._db.cursor()
        self._synthetic_rows: list[tuple] | None = None
        self._synthetic_description = None
        self.closed = False

    @property
    def description(self):
        if self._synthetic_rows is not None:
            return self._synthetic_description
        return self._inner.description

    def execute(self, sql: str, parameters: tuple = ()):
        if self.closed or self.connection.closed:
            raise RuntimeError("Cursor ou conexao ja encerrada")
        if not isinstance(sql, str):
            raise ValueError("Instrucao SQL invalida")
        compact = " ".join(sql.strip().split())
        self.connection.audit.data["sql_statements"].append(compact)

        # Injeção controlada para ensaio de timeout no Job Object (C3).
        sleep_seconds = self.connection.sleep_seconds
        if sleep_seconds > 0 and compact.upper().startswith("SELECT") and "bethadba." in compact.lower():
            time.sleep(sleep_seconds)

        if compact == "SET TEMPORARY OPTION request_timeout = 15":
            self.connection.request_timeout = "15"
            self._synthetic_rows = []
            self._synthetic_description = None
            self.connection.audit.record("session_option", option="request_timeout", value="15")
            return self

        if compact == "SELECT CONNECTION_PROPERTY('request_timeout')":
            self._synthetic_rows = [(self.connection.request_timeout,)]
            self._synthetic_description = (("request_timeout", None, None, None, None, None, None),)
            self.connection.audit.record("session_probe", probe="request_timeout")
            return self

        if compact == "SELECT PROPERTY('Name'), DB_PROPERTY('Name'), DB_PROPERTY('File'), CURRENT USER, CONNECTION_PROPERTY('CommNetworkLink')":
            self._synthetic_rows = [self.connection.identity]
            self._synthetic_description = tuple((f"col{i}", None, None, None, None, None, None) for i in range(5))
            self.connection.audit.record("session_probe", probe="identity")
            return self

        if compact == "SELECT CONNECTION_PROPERTY('isolation_level')":
            self.connection.audit.data["isolation_checks"] += 1
            self._synthetic_rows = [(self.connection.isolation_level,)]
            self._synthetic_description = (("isolation_level", None, None, None, None, None, None),)
            self.connection.audit.record("isolation_check", level=self.connection.isolation_level)
            return self

        if not compact.upper().startswith("SELECT ") or _WRITE_KEYWORDS.search(compact):
            self.connection.audit.data["dml_ddl_attempts"] += 1
            self.connection.audit.record("dml_ddl_blocked", statement=compact)
            raise PermissionError("Escrita DML/DDL bloqueada pela fonte sintetica somente leitura")

        self._synthetic_rows = None
        self._synthetic_description = None
        bound = tuple(_normalize_param(item) for item in parameters)
        self._inner.execute(sql, bound)
        self.connection.audit.record("sql_select")
        return self

    def fetchone(self):
        if self._synthetic_rows is not None:
            return self._synthetic_rows.pop(0) if self._synthetic_rows else None
        return self._inner.fetchone()

    def fetchmany(self, size=1):
        if self._synthetic_rows is not None:
            batch = self._synthetic_rows[:size]
            del self._synthetic_rows[:size]
            return batch
        return self._inner.fetchmany(size)

    def fetchall(self):
        if self._synthetic_rows is not None:
            rows = list(self._synthetic_rows)
            self._synthetic_rows.clear()
            return rows
        return self._inner.fetchall()

    def close(self):
        if not self.closed:
            self.closed = True
            self._inner.close()


class SyntheticReadOnlyConnection:
    """Conexao DB-API sintetica compatível com o contrato SQL Anywhere do IBD."""

    def __init__(
        self,
        source_db_path: Path,
        *,
        identity: tuple[str, str, str, str, str],
        audit: AuditRecorder,
        allow_snapshot: bool = True,
        sleep_seconds: float = 0.0,
    ):
        self.source_db_path = Path(source_db_path).resolve()
        if not self.source_db_path.is_file():
            raise FileNotFoundError("Banco sintetico de origem ausente")
        self.identity = identity
        self.audit = audit
        self.allow_snapshot = allow_snapshot
        self.sleep_seconds = sleep_seconds
        self.autocommit = False
        self.request_timeout = None
        self.isolation_level = "read committed"
        self.closed = False

        # Abre memoria privada com URI habilitado e anexa o arquivo sintetico somente leitura.
        self._db = sqlite3.connect("file::memory:?cache=private", uri=True)
        readonly_uri = self.source_db_path.as_uri() + "?mode=ro"
        self._db.execute("ATTACH DATABASE ? AS bethadba", (readonly_uri,))
        self._db.execute("PRAGMA query_only = ON")
        self._db.set_authorizer(self._authorize)

        self.audit.data["active_connections"] += 1
        self.audit.record("connect")

    @staticmethod
    def _authorize(action, arg1, arg2, db_name, trigger_name):
        return sqlite3.SQLITE_OK if action in _ALLOWED_SQLITE_ACTIONS else sqlite3.SQLITE_DENY

    def set_attr(self, attr: int, value: int):
        if self.closed:
            raise RuntimeError("Conexao encerrada")
        self.audit.data["isolation_set_attrs"].append([attr, value])
        if attr == SA_SQL_ATTR_TXN_ISOLATION and value == SA_SQL_TXN_SNAPSHOT:
            if self.allow_snapshot:
                self.isolation_level = "snapshot"
            self.audit.record("set_attr", attr=attr, value=value, applied=self.isolation_level)
        else:
            raise ValueError("Atributo ODBC nao suportado no adaptador sintetico")

    def cursor(self):
        if self.closed:
            raise RuntimeError("Conexao encerrada")
        return SyntheticReadOnlyCursor(self)

    def rollback(self):
        if self.closed:
            return
        self._db.rollback()
        self.audit.data["rollback_count"] += 1
        self.audit.record("rollback", count=self.audit.data["rollback_count"])

    def close(self):
        if not self.closed:
            self.closed = True
            self._db.close()
            self.audit.data["active_connections"] = max(0, self.audit.data["active_connections"] - 1)
            self.audit.data["closed"] = True
            self.audit.record("close")


def _load_supervisor():
    spec = importlib.util.spec_from_file_location("d216b_real_supervisor", _SUPERVISOR_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    supervisor = _load_supervisor()
    raw = sys.stdin.buffer.read(supervisor.MAX_INPUT + 1)
    values = json.loads(raw)

    source_db = Path(os.environ["IBD_D216B_SOURCE_DB"])
    audit_path = Path(os.environ["IBD_D216B_AUDIT_FILE"]) if os.environ.get("IBD_D216B_AUDIT_FILE") else None
    fault = os.environ.get("IBD_D216B_FAULT", "")
    audit = AuditRecorder(audit_path)

    expected_identity = (
        values["server"],
        values["database"],
        values["file_identity"],
        "EXTERNO",
        "SharedMemory",
    )
    if fault == "wrong_identity":
        expected_identity = ("wrong_server", *expected_identity[1:])

    allow_snapshot = fault != "no_snapshot_isolation"
    sleep_seconds = 0.0
    if fault.startswith("sleep_seconds:"):
        sleep_seconds = float(fault.split(":", 1)[1])

    def synthetic_connect(connection_string, **kwargs):
        if "LINKS=ShMem" not in connection_string or "ASTART=NO" not in connection_string or "TCPIP" in connection_string:
            raise RuntimeError("Politica de transporte ShMem violada")
        if kwargs != {"UID": "EXTERNO", "PWD": values["pwd"], "timeout": 15, "autocommit": False}:
            raise RuntimeError("Politica ODBC incompativel")
        return SyntheticReadOnlyConnection(
            source_db,
            identity=expected_identity,
            audit=audit,
            allow_snapshot=allow_snapshot,
            sleep_seconds=sleep_seconds,
        )

    # Carrega o modulo real de custodia e apenas envolve write_private_snapshot
    # para auditar que rollback() e close() ocorreram ANTES da gravacao privada.
    storage = supervisor._load_private_sqlite()
    original_write = storage.write_private_snapshot

    def audited_write_private_snapshot(*args, **kwargs):
        if (
            audit.data["active_connections"] != 0
            or audit.data["rollback_count"] < 1
            or not audit.data["closed"]
            or audit.data["dml_ddl_attempts"] != 0
        ):
            raise RuntimeError("Invariante somente leitura/fechamento violada antes da custodia privada")
        audit.record("before_private_write")
        identifier = original_write(*args, **kwargs)
        audit.data["snapshot_id"] = identifier
        audit.record("after_private_write", snapshot_id=identifier)
        return identifier

    storage.write_private_snapshot = audited_write_private_snapshot
    supervisor._load_private_sqlite = lambda: storage
    sys.modules["pyodbc"] = SimpleNamespace(connect=synthetic_connect)
    sys.stdin = SimpleNamespace(buffer=io.BytesIO(raw))
    return supervisor._worker()


if __name__ == "__main__":
    raise SystemExit(main())
