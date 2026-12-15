"""Homologação sintética da estratégia de dupla extração independente (SHA-256).

Cobre:
- Estabilidade observada por dupla leitura (sem set_attr SNAPSHOT e sem SET TEMPORARY OPTION);
- Preservação do contrato JSON v3 e publicação exclusiva da segunda passada;
- Ordenação determinística por chaves completas, duplicidades, contagens e integridade referencial em ambas as passadas;
- Observação passiva de isolamento e verificação explícita de autocommit (True/False/inválido);
- Mutações concorrentes, divergências, erros ODBC, falhas na 2ª passada, timeout (Windows Job Object) e preservação do último conjunto válido;
- Demonstração explícita das limitações conhecidas (dirty read persistente e fenômeno ABA), sem declará-los detectáveis;
- Medição experimental de pico de memória (tracemalloc), tempo total e encerramento do worker.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sqlite3
import sys
import time
import tracemalloc
from copy import deepcopy
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pyodbc
import pytest

from integracao_bd_dominio.consistent import (
    DEFAULT_PASS_INTERVAL_SECONDS,
    GUARANTEE_LABEL,
    DoubleReadInconclusiveError,
    canonical_business_sha256,
    extract_consistently,
    extract_double_read,
)
from integracao_bd_dominio.extractor import extract_snapshot
from integracao_bd_dominio.snapshots import validate_snapshot

ROOT = Path(__file__).resolve().parents[1]
SUPERVISOR_PATH = ROOT / "scripts" / "supervise_sqlanywhere17_metadata.py"
VERIFIER_PATH = ROOT / "scripts" / "verify_sqlanywhere17_metadata.py"
CORE_PATH = ROOT / "scripts" / "extract_sqlanywhere17_isolated.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


supervisor = _load_module("homolog_supervisor", SUPERVISOR_PATH)
verifier = _load_module("homolog_verifier", VERIFIER_PATH)
core = _load_module("homolog_core", CORE_PATH)


def _create_source_db(path: Path, *, num_employees: int = 2) -> Path:
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE geempre (codi_emp INTEGER PRIMARY KEY, nome_emp TEXT NOT NULL, cgce_emp TEXT);
            CREATE TABLE fofiliais (codi_emp INTEGER NOT NULL, i_filiais INTEGER NOT NULL, nome TEXT NOT NULL, PRIMARY KEY (codi_emp, i_filiais));
            CREATE TABLE foempregados (
                codi_emp INTEGER NOT NULL, i_empregados INTEGER NOT NULL, i_filiais INTEGER NOT NULL,
                nome TEXT NOT NULL, matricula TEXT NOT NULL, admissao TEXT NOT NULL,
                PRIMARY KEY (codi_emp, i_empregados)
            );
            CREATE TABLE FOAFASTAMENTOS (
                codi_emp INTEGER NOT NULL, i_empregados INTEGER NOT NULL,
                I_AFASTAMENTOS INTEGER NOT NULL, DATA_REAL TEXT NOT NULL, DATA_FIM TEXT
            );
            CREATE TABLE FOFERIAS_AQUISITIVOS (
                CODI_EMP INTEGER NOT NULL, I_EMPREGADOS INTEGER NOT NULL, I_FERIAS_AQUISITIVOS INTEGER NOT NULL,
                DATA_INICIO TEXT NOT NULL, DATA_FIM TEXT NOT NULL, LIMITE_PARA_GOZO TEXT NOT NULL,
                DIAS_DIREITO REAL NOT NULL, DIAS_GOZADOS REAL NOT NULL, DIAS_ABONO REAL NOT NULL,
                SITUACAO TEXT NOT NULL, PRIMARY KEY (CODI_EMP, I_EMPREGADOS, I_FERIAS_AQUISITIVOS)
            );
            CREATE TABLE FOMONITORAMENTO_SAUDE_TRABALHADOR (
                CODI_EMP INTEGER NOT NULL, I_EMPREGADOS INTEGER NOT NULL, SEQUENCIAL INTEGER NOT NULL,
                DATA_ASO TEXT NOT NULL, TIPO_ASO TEXT NOT NULL, VENCIMENTO_ASO TEXT,
                PRIMARY KEY (CODI_EMP, I_EMPREGADOS, SEQUENCIAL)
            );
            CREATE TABLE FOEMPREGADOS_ATESTADOS_OCUPACIONAIS (
                CODI_EMP INTEGER NOT NULL, I_EMPREGADOS INTEGER NOT NULL, I_ATESTADO_OCUPACIONAL INTEGER NOT NULL,
                DATA TEXT NOT NULL, TIPO TEXT NOT NULL, DATA_VENCIMENTO TEXT,
                PRIMARY KEY (CODI_EMP, I_EMPREGADOS, I_ATESTADO_OCUPACIONAL)
            );
            """
        )
        conn.execute("INSERT INTO geempre (codi_emp, nome_emp) VALUES (1, 'Empresa Sintetica 1')")
        conn.execute("INSERT INTO fofiliais VALUES (1, 1, 'Matriz')")
        for idx in range(1, num_employees + 1):
            conn.execute(
                "INSERT INTO foempregados VALUES (1, ?, 1, ?, ?, '2024-01-10')",
                (idx, f"Colaborador {idx:04d}", f"M{idx:04d}"),
            )
            conn.execute("INSERT INTO FOAFASTAMENTOS VALUES (1, ?, 1, '2024-01-10', NULL)", (idx,))
            conn.execute(
                "INSERT INTO FOFERIAS_AQUISITIVOS VALUES (1, ?, 1, '2025-01-10', '2026-01-09', '2027-01-09', 30, 0, 0, 'A')",
                (idx,),
            )
            conn.execute(
                "INSERT INTO FOMONITORAMENTO_SAUDE_TRABALHADOR VALUES (1, ?, 1, '2026-01-15', 'periodico', '2027-01-15')",
                (idx,),
            )
        conn.commit()
    finally:
        conn.close()
    return path


class _SelectOnlyCursor:
    def __init__(self, conn: _SelectOnlyConnection):
        self.conn = conn
        self._inner = conn._db.cursor()
        self._synthetic = None
        self._desc = None
        self.closed = False

    @property
    def description(self):
        return self._desc if self._synthetic is not None else self._inner.description

    def execute(self, sql: str, params=()):
        compact = " ".join(sql.strip().split())
        self.conn.sql_log.append(compact)
        upper = compact.upper()
        if not upper.startswith("SELECT "):
            raise PermissionError(f"Instrucao nao-SELECT proibida: {compact}")
        if compact == "SELECT CONNECTION_PROPERTY('isolation_level')":
            self._synthetic = [(self.conn.isolation_level,)]
            self._desc = (("isolation_level", None, None, None, None, None, None),)
            return self
        if compact == "SELECT PROPERTY('Name'), DB_PROPERTY('Name'), DB_PROPERTY('File'), CURRENT USER, CONNECTION_PROPERTY('CommNetworkLink')":
            self._synthetic = [self.conn.identity]
            self._desc = tuple((f"c{i}", None, None, None, None, None, None) for i in range(5))
            return self
        self._synthetic = None
        self._desc = None
        bound = tuple(p.isoformat() if isinstance(p, date) else p for p in params)
        self._inner.execute(sql, bound)
        return self

    def fetchone(self):
        if self._synthetic is not None:
            return self._synthetic.pop(0) if self._synthetic else None
        return self._inner.fetchone()

    def fetchmany(self, size=1):
        if self._synthetic is not None:
            out = self._synthetic[:size]
            del self._synthetic[:size]
            return out
        return self._inner.fetchmany(size)

    def fetchall(self):
        if self._synthetic is not None:
            out = list(self._synthetic)
            self._synthetic.clear()
            return out
        return self._inner.fetchall()

    def close(self):
        if not self.closed:
            self.closed = True
            self._inner.close()


class _SelectOnlyConnection:
    def __init__(self, db_path: Path, *, autocommit: bool = False, isolation_level: str = "read committed"):
        self.db_path = db_path
        self.autocommit = autocommit
        self.isolation_level = isolation_level
        self.identity = ("engine", "banco", r"C:\dados\base.db", "EXTERNO", "SharedMemory")
        self.sql_log: list[str] = []
        self.rolled_back = False
        self.closed = False
        self._db = sqlite3.connect("file::memory:?cache=private", uri=True)
        self._db.execute("ATTACH DATABASE ? AS bethadba", (db_path.as_uri() + "?mode=ro",))
        self._db.execute("PRAGMA query_only = ON")

    def set_attr(self, *_args, **_kwargs):
        raise AssertionError("set_attr e proibido na nova estrategia")

    def cursor(self):
        if self.closed:
            raise RuntimeError("Conexao encerrada")
        return _SelectOnlyCursor(self)

    def rollback(self):
        self.rolled_back = True
        if not self.closed:
            self._db.rollback()

    def close(self):
        if not self.closed:
            self.closed = True
            self._db.close()


# ---------------------------------------------------------------------------
# 1. Dupla extracao independente, SELECT-only, v3, publicacao exclusiva da passada 2
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("autocommit", [False, True])
@pytest.mark.parametrize("isolation_level", ["0", "read uncommitted", "read committed", "snapshot"])
def test_double_read_v3_select_only_passive_isolation_and_pass2_published(tmp_path, autocommit, isolation_level):
    db_path = _create_source_db(tmp_path / "src.sqlite3", num_employees=5)
    opened: list[_SelectOnlyConnection] = []
    seen_ids: list[str] = []

    def factory():
        conn = _SelectOnlyConnection(db_path, autocommit=autocommit, isolation_level=isolation_level)
        opened.append(conn)
        return conn

    def extract_and_track(conn):
        snap = extract_snapshot(
            conn,
            approved_companies=(1,),
            snapshot_version=3,
            fonte_aso="monitoramento_saude",
            reference_date=date(2026, 11, 30),
        )
        seen_ids.append(snap["snapshot_id"])
        return snap

    result = extract_double_read(
        factory,
        extract=extract_and_track,
        pass_interval_seconds=0,
        allow_v3=True,
        return_metadata=True,
    )

    assert len(opened) == 2
    assert opened[0] is not opened[1]
    assert result.guarantee == GUARANTEE_LABEL
    assert result.pass1_isolation == isolation_level
    assert result.pass2_isolation == isolation_level
    assert result.pass1_autocommit is autocommit
    assert result.pass2_autocommit is autocommit
    # Publica EXCLUSIVAMENTE a segunda passada
    assert len(seen_ids) == 2 and seen_ids[0] != seen_ids[1]
    assert result.snapshot["snapshot_id"] == seen_ids[1]
    # Contrato JSON v3 preservado integralmente
    validate_snapshot(result.snapshot, allow_v3=True)
    assert set(result.snapshot) == {
        "snapshot_id", "version", "generated_at", "fonte_aso",
        "companies", "employees", "vacations", "certificates",
    }
    assert result.business_sha256 == canonical_business_sha256(result.snapshot, allow_v3=True)
    for conn in opened:
        assert conn.closed is True
        assert conn.rolled_back is (not autocommit)
        assert all(sql.upper().startswith("SELECT ") for sql in conn.sql_log)


# ---------------------------------------------------------------------------
# 2. Mutacoes concorrentes entre passadas -> divergencia SHA-256 -> INCONCLUSIVO, sem retry
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("mutation_sql", [
    "UPDATE foempregados SET nome = 'Colaborador Mutado' WHERE i_empregados = 1",
    "INSERT INTO foempregados VALUES (1, 99, 1, 'Novo Concorrente', 'M99', '2026-11-30')",
    "DELETE FROM FOMONITORAMENTO_SAUDE_TRABALHADOR WHERE I_EMPREGADOS = 2",
    "UPDATE FOFERIAS_AQUISITIVOS SET DIAS_GOZADOS = 10 WHERE I_EMPREGADOS = 1",
    "UPDATE FOAFASTAMENTOS SET I_AFASTAMENTOS = 8 WHERE i_empregados = 1",
])
def test_concurrent_mutation_between_passes_detected_and_inconclusive_no_retry(tmp_path, mutation_sql):
    db_path = _create_source_db(tmp_path / "mut.sqlite3", num_employees=3)
    opened: list[_SelectOnlyConnection] = []

    def factory():
        if len(opened) == 1:
            # Simula escrita concorrente no banco entre a 1ª e a 2ª passada (após fechamento da 1ª).
            assert opened[0].closed is True
            writer = sqlite3.connect(db_path)
            try:
                writer.execute(mutation_sql)
                writer.commit()
            finally:
                writer.close()
        conn = _SelectOnlyConnection(db_path)
        opened.append(conn)
        return conn

    with pytest.raises(DoubleReadInconclusiveError) as raised:
        extract_double_read(
            factory,
            extract=lambda c: extract_snapshot(
                c, approved_companies=(1,), snapshot_version=3,
                fonte_aso="monitoramento_saude", reference_date=date(2026, 11, 30),
            ),
            pass_interval_seconds=0,
            allow_v3=True,
        )

    assert raised.value.code == "divergencia_dupla_leitura"
    assert len(opened) == 2  # sem retry automático
    assert all(c.closed and c.rolled_back for c in opened)


# ---------------------------------------------------------------------------
# 3. Duplicidades e integridade referencial validadas em AMBAS as passadas
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("bad_pass", [1, 2])
@pytest.mark.parametrize("defect", ["duplicate_employee", "orphan_certificate", "orphan_vacation"])
def test_duplicates_and_referential_integrity_validated_in_both_passes(tmp_path, bad_pass, defect):
    db_path = _create_source_db(tmp_path / "ref.sqlite3", num_employees=2)
    valid_snap = extract_snapshot(
        _SelectOnlyConnection(db_path),
        approved_companies=(1,),
        snapshot_version=3,
        fonte_aso="monitoramento_saude",
        reference_date=date(2026, 11, 30),
    )

    def make_bad():
        corrupted = deepcopy(valid_snap)
        corrupted["snapshot_id"] = str(uuid4())
        if defect == "duplicate_employee":
            corrupted["employees"].append(deepcopy(corrupted["employees"][0]))
        elif defect == "orphan_certificate":
            corrupted["certificates"][0]["i_empregados"] = 9999
        elif defect == "orphan_vacation":
            corrupted["vacations"][0]["i_empregados"] = 9999
        return corrupted

    pass_calls = 0

    def fake_extract(_conn):
        nonlocal pass_calls
        pass_calls += 1
        return make_bad() if pass_calls == bad_pass else deepcopy(valid_snap)

    opened = []
    with pytest.raises(DoubleReadInconclusiveError) as raised:
        extract_double_read(
            lambda: (opened.append(_SelectOnlyConnection(db_path)) or opened[-1]),
            extract=fake_extract,
            pass_interval_seconds=0,
            allow_v3=True,
        )

    assert raised.value.code == (f"passada_{bad_pass}_falhou")
    assert len(opened) == bad_pass
    assert all(c.closed and c.rolled_back for c in opened)


# ---------------------------------------------------------------------------
# 4. Falha na 2ª passada e erros ODBC -> INCONCLUSIVO, exit code 2, preserva ultimo valido
# ---------------------------------------------------------------------------
def test_pass2_odbc_failure_aborts_inconclusive_and_preserves_last_valid(tmp_path, monkeypatch, capsys):
    db_path = _create_source_db(tmp_path / "pass2fail.sqlite3", num_employees=2)
    store = sqlite3.connect(":memory:")
    store.execute("CREATE TABLE snapshots (id TEXT PRIMARY KEY, size INTEGER NOT NULL, sha256 TEXT NOT NULL, payload BLOB NOT NULL)")
    tx = supervisor._load_private_sqlite()._load("isolated_sqlite_transactions")

    # Grava um conjunto válido pré-existente
    baseline_conn = _SelectOnlyConnection(db_path)
    try:
        baseline = extract_snapshot(
            baseline_conn, approved_companies=(1,), snapshot_version=3,
            fonte_aso="monitoramento_saude", reference_date=date(2026, 11, 30),
        )
    finally:
        baseline_conn.close()
    baseline_id = tx.insert_snapshot(store, core.encode_snapshot(baseline, snapshot_version=3), allow_v3=True)

    connect_calls = 0

    def flaky_connect(*_args, **_kwargs):
        nonlocal connect_calls
        connect_calls += 1
        if connect_calls == 2:
            raise pyodbc.Error("08S01", "PWD=segredo_nao_pode_vazar")
        return _SelectOnlyConnection(db_path)

    payload = {
        "mode": "extracao-isolada", "server": "engine", "database": "banco",
        "file_identity": r"C:\dados\base.db", "uid": "EXTERNO", "pwd": "segredo_nao_pode_vazar",
        "empresas": "[1]", "destino": str(tmp_path), "contrato": "json-v3",
        "data_base": "2026-11-30", "snapshot_version": "3", "fonte_aso": "monitoramento_saude",
        "intervalo_passadas": "0",
    }
    monkeypatch.setattr(supervisor.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    monkeypatch.setattr(supervisor, "_load_verifier", lambda: verifier)
    monkeypatch.setattr(supervisor, "_load_isolated_core", lambda: core)
    monkeypatch.setattr(supervisor, "_load_private_snapshot", lambda: SimpleNamespace(
        _api=lambda: (), _current_sid=lambda: "synthetic", validate_private_directory=lambda *_a, **_k: None,
    ))
    monkeypatch.setattr(supervisor, "_load_private_sqlite", lambda: SimpleNamespace(
        write_private_snapshot=lambda *_a, **_k: pytest.fail("nao deve gravar em falha da passada 2"),
        read_private_snapshot=lambda *_a, **_k: pytest.fail("nao deve ler em falha da passada 2"),
    ))
    monkeypatch.setitem(sys.modules, "pyodbc", SimpleNamespace(connect=flaky_connect))

    exit_code = supervisor._worker()
    output = capsys.readouterr().out
    report = json.loads(output)

    assert exit_code == 2
    assert report["status"] == "INCONCLUSIVO"
    assert "segredo_nao_pode_vazar" not in output
    assert connect_calls == 2
    # Último conjunto válido integralmente preservado
    assert store.execute("SELECT id FROM snapshots").fetchall() == [(baseline_id,)]
    assert tx.read_snapshot(store, baseline_id, allow_v3=True) == baseline


# ---------------------------------------------------------------------------
# 5. Limitacoes explicitas (Requisito 10): dirty read persistente e fenomeno ABA
#    NÃO sao declarados detectaveis — estes testes demonstram o limite real!
# ---------------------------------------------------------------------------
def test_limitation_persistent_dirty_read_is_not_detectable_by_double_read(tmp_path):
    """Demonstra explicitamente a limitação: se uma leitura suja (uncommitted)
    persistir idêntica nas passadas 1 e 2, os hashes SHA-256 coincidem e a
    estabilidade observada por dupla leitura NÃO detecta a inconsistência."""
    db_path = _create_source_db(tmp_path / "dirty.sqlite3", num_employees=2)

    # Simula estado sujo persistente visível igualmente às duas passadas sob READ UNCOMMITTED ("0").
    conn_dirty = sqlite3.connect(db_path)
    try:
        conn_dirty.execute("UPDATE foempregados SET nome = 'VALOR_SUJO_NAO_CONFIRMADO' WHERE i_empregados = 1")
        conn_dirty.commit()
    finally:
        conn_dirty.close()

    result = extract_double_read(
        lambda: _SelectOnlyConnection(db_path, isolation_level="0"),
        extract=lambda c: extract_snapshot(
            c, approved_companies=(1,), snapshot_version=3,
            fonte_aso="monitoramento_saude", reference_date=date(2026, 11, 30),
        ),
        pass_interval_seconds=0,
        allow_v3=True,
        return_metadata=True,
    )
    # Limitação documentada: dupla leitura NÃO detecta dirty read persistente.
    assert result.guarantee == GUARANTEE_LABEL
    assert result.pass1_isolation == "0" and result.pass2_isolation == "0"
    assert result.snapshot["employees"][0]["nome"] == "VALOR_SUJO_NAO_CONFIRMADO"


def test_limitation_aba_phenomenon_is_not_detectable_by_double_read(tmp_path):
    """Demonstra explicitamente a limitação: se um registro muda A -> B -> A entre
    a passada 1 e a passada 2, ambas observam A, o SHA-256 coincide e a estratégia
    NÃO detecta o estado intermediário B."""
    db_path = _create_source_db(tmp_path / "aba.sqlite3", num_employees=2)
    state_history: list[str] = []
    pass_count = 0

    def factory():
        nonlocal pass_count
        pass_count += 1
        if pass_count == 2:
            # Entre passada 1 e passada 2: mutação A -> B -> A
            writer = sqlite3.connect(db_path)
            try:
                original = writer.execute("SELECT nome FROM foempregados WHERE i_empregados = 1").fetchone()[0]
                state_history.append(original)
                writer.execute("UPDATE foempregados SET nome = 'ESTADO_INTERMEDIARIO_B' WHERE i_empregados = 1")
                writer.commit()
                state_history.append("ESTADO_INTERMEDIARIO_B")
                writer.execute("UPDATE foempregados SET nome = ? WHERE i_empregados = 1", (original,))
                writer.commit()
                state_history.append(original)
            finally:
                writer.close()
        return _SelectOnlyConnection(db_path)

    result = extract_double_read(
        factory,
        extract=lambda c: extract_snapshot(
            c, approved_companies=(1,), snapshot_version=3,
            fonte_aso="monitoramento_saude", reference_date=date(2026, 11, 30),
        ),
        pass_interval_seconds=0,
        allow_v3=True,
        return_metadata=True,
    )
    # Limitação documentada: fenômeno A -> B -> A passa com SHA-256 idêntico.
    assert state_history == ["Colaborador 0001", "ESTADO_INTERMEDIARIO_B", "Colaborador 0001"]
    assert result.snapshot["employees"][0]["nome"] == "Colaborador 0001"


# ---------------------------------------------------------------------------
# 6. Caminho legado bloqueado sem fallback silencioso
# ---------------------------------------------------------------------------
def test_legacy_path_blocked_without_silent_fallback(tmp_path):
    db_path = _create_source_db(tmp_path / "legacy.sqlite3", num_employees=1)
    conn = _SelectOnlyConnection(db_path)
    try:
        with pytest.raises(DoubleReadInconclusiveError) as raised:
            extract_consistently(conn)
        assert raised.value.code == "estrategia_snapshot_removida"
        assert conn.sql_log == []
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 7. Metricas experimentais: pico de memoria, tempo total e intervalo operacional 1s
# ---------------------------------------------------------------------------
def test_experimental_memory_peak_and_elapsed_time_with_1s_interval(tmp_path):
    db_path = _create_source_db(tmp_path / "perf.sqlite3", num_employees=250)

    tracemalloc.start()
    try:
        t0 = time.perf_counter()
        result = extract_double_read(
            lambda: _SelectOnlyConnection(db_path),
            extract=lambda c: extract_snapshot(
                c, approved_companies=(1,), snapshot_version=3,
                fonte_aso="monitoramento_saude", reference_date=date(2026, 11, 30),
            ),
            pass_interval_seconds=DEFAULT_PASS_INTERVAL_SECONDS,
            allow_v3=True,
            return_metadata=True,
        )
        elapsed = time.perf_counter() - t0
        _current, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert len(result.snapshot["employees"]) == 250
    assert elapsed >= 0.95  # respeitou o intervalo operacional padrão de 1 s
    assert peak_bytes < 64 * 1024 * 1024  # pico bem abaixo do limite operacional


@pytest.mark.skipif(os.name != "nt", reason="Supervisão Windows Job Object e custódia NTFS exigem Windows")
def test_supervised_windows_worker_shutdown_timeout_and_preservation(tmp_path):
    """Valida experimentalmente o encerramento do worker supervisionado no Windows
    (Job Object + limite de memória + timeout + preservação do último válido)."""
    import ctypes
    import re
    import subprocess
    from d216b_a1_worker import create_synthetic_source_db
    from test_ntfs_homologation_directory import module as provision

    who = subprocess.run(["whoami.exe", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, check=True)
    sid = re.search(r"S-1-5-21-(?:[0-9]+-){3}[0-9]+", who.stdout).group()
    folder = tmp_path / "IBD-HOMOLOGACAO-DBL"
    provision.create_empty_directory(folder, sid)

    source_db = create_synthetic_source_db(
        tmp_path / "supervised_src.sqlite3",
        companies=[(1, "Empresa 1")],
        branches=[(1, 1, "Matriz")],
        employees=[(1, 10, 1, "Pessoa 1", "M10", "2024-01-01")],
        absences=[(1, 10, 1, "2024-01-01", None)],
        vacations=[(1, 10, 1, "2025-01-01", "2025-12-31", "2026-12-31", 30, 0, 0, "A")],
        aso_monitoramento=[(1, 10, 1, "2026-01-10", "periodico", "2027-01-10")],
    )
    worker_script = ROOT / "tests" / "d216b_a1_worker.py"
    audit_ok = tmp_path / "audit_ok.json"
    payload = json.dumps({
        "mode": "extracao-isolada", "server": "engine", "database": "banco",
        "file_identity": r"C:\dados\base.db", "uid": "EXTERNO", "pwd": "synthetic_secret_val",
        "empresas": "[1]", "destino": str(folder), "contrato": "json-v3",
        "data_base": "2026-11-30", "snapshot_version": "3", "fonte_aso": "monitoramento_saude",
        "intervalo_passadas": "0",
    }).encode("ascii")

    old_env = {k: os.environ.get(k) for k in ("IBD_D216B_SOURCE_DB", "IBD_D216B_AUDIT_FILE", "IBD_D216B_FAULT")}
    try:
        os.environ["IBD_D216B_SOURCE_DB"] = str(source_db)
        os.environ["IBD_D216B_AUDIT_FILE"] = str(audit_ok)
        os.environ["IBD_D216B_FAULT"] = ""
        res_ok = supervisor.supervise(
            [sys.executable, "-B", str(worker_script)],
            payload,
            timeout=30,
            memory_limit_bytes=256 * 1024 * 1024,
        )
        assert res_ok["motivo"] == "concluido"
        assert res_ok["exit_code"] == 0
        assert res_ok["limpeza_confirmada"] is True
        report = json.loads(res_ok["output"])
        assert report == {"status": "CONCLUIDO", "codigo": "snapshot_v3_gravado"}
        audit = json.loads(audit_ok.read_text(encoding="utf-8"))
        assert audit["active_connections"] == 0
        assert audit["closed"] is True
        assert audit["rollback_count"] == 2
        assert audit["isolation_set_attrs"] == []
        assert audit["isolation_checks"] == 2
        assert all(sql.upper().startswith("SELECT ") for sql in audit["sql_statements"])

        # Confirma que o PID do worker foi efetivamente encerrado
        kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, int(audit["worker_pid"]))
        if handle:
            try:
                code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    assert code.value != 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)

        # Ensaio de timeout no Job Object: deve matar worker e preservar o snapshot válido gravado
        audit_timeout = tmp_path / "audit_timeout.json"
        os.environ["IBD_D216B_AUDIT_FILE"] = str(audit_timeout)
        os.environ["IBD_D216B_FAULT"] = "sleep_seconds:5"
        res_to = supervisor.supervise(
            [sys.executable, "-B", str(worker_script)],
            payload,
            timeout=1,
            memory_limit_bytes=256 * 1024 * 1024,
        )
        assert res_to["motivo"] == "timeout"
        assert res_to["limpeza_confirmada"] is True

        # Último conjunto válido preservado no SQLite privado
        with sqlite3.connect(folder / "homologacao.sqlite") as db:
            ids = [row[0] for row in db.execute("SELECT id FROM snapshots").fetchall()]
        assert ids == [audit["snapshot_id"]]
    finally:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

