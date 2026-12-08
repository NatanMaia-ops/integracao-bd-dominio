"""Testes sintéticos para os scripts de coleta de evidências de Férias e supervisão."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import time
from uuid import uuid4

import pytest

from integracao_bd_dominio.snapshots import import_snapshot

ROOT = Path(__file__).resolve().parents[1]


def _load(rel_path: str, name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_script1_snapshot_v3_readonly_anonymizes_and_preserves_null_vs_zero(tmp_path):
    script1 = _load("scripts/homologacao/diagnose_ferias_snapshot_v3.py", "diagnose_ferias_snapshot_v3")
    db_path = tmp_path / "painel_sintetico.sqlite3"
    snapshot = {
        "snapshot_id": str(uuid4()),
        "version": 3,
        "generated_at": "2026-12-08T10:00:00+00:00",
        "fonte_aso": "atestados_ocupacionais",
        "companies": [
            {"codi_emp": 1, "nome_emp": "Empresa Outra"},
            {"codi_emp": 6, "nome_emp": "Empresa Alvo 6"},
        ],
        "employees": [
            {
                "codi_emp": 1,
                "i_empregados": 101,
                "i_filiais": 1,
                "nome": "Pessoa Fora Escopo",
                "situacao_funcional": "ativo",
            },
            {
                "codi_emp": 6,
                "i_empregados": 99123,
                "i_filiais": 1,
                "nome": "Nome Pessoal Confidencial A",
                "situacao_funcional": "ativo",
            },
            {
                "codi_emp": 6,
                "i_empregados": 99456,
                "i_filiais": 1,
                "nome": "Nome Pessoal Confidencial B",
                "situacao_funcional": "desconhecida",
            },
        ],
        "vacations": [
            {
                "codi_emp": 1,
                "i_empregados": 101,
                "i_ferias_aquisitivos": 1,
                "data_inicio": "2025-01-01",
                "data_fim": "2025-12-31",
                "limite_para_gozo": "2026-12-31",
                "situacao": 1,
                "dias_direito": 30,
                "dias_gozados": 0,
                "dias_abono": 0,
            },
            {
                "codi_emp": 6,
                "i_empregados": 99123,
                "i_ferias_aquisitivos": 1,
                "data_inicio": "2024-03-01",
                "data_fim": "2025-02-28",
                "limite_para_gozo": "2026-02-28",
                "situacao": 2,
                "dias_direito": 30,
                "dias_gozados": 30,
                "dias_abono": 0,
            },
            {
                "codi_emp": 6,
                "i_empregados": 99123,
                "i_ferias_aquisitivos": 2,
                "data_inicio": "2025-03-01",
                "data_fim": "2026-02-28",
                "limite_para_gozo": "2027-02-28",
                "situacao": 1,
                "dias_direito": 30,
                "dias_gozados": 0,
                "dias_abono": None,
            },
            {
                "codi_emp": 6,
                "i_empregados": 99456,
                "i_ferias_aquisitivos": 1,
                "data_inicio": "2026-06-01",
                "data_fim": None,
                "limite_para_gozo": None,
                "situacao": None,
                "dias_direito": None,
                "dias_gozados": None,
                "dias_abono": None,
            },
        ],
        "certificates": [],
    }
    import_snapshot(db_path, snapshot, allow_v3=True)
    before_sha = hashlib.sha256(db_path.read_bytes()).hexdigest()

    out_file = tmp_path / "out_snapshot.json"
    exit_code = script1.main(["--sqlite", str(db_path), "--company", "6", "--output", str(out_file)])
    assert exit_code == 0
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == before_sha

    report_text = out_file.read_text(encoding="utf-8")
    assert "Nome Pessoal Confidencial" not in report_text
    assert "Pessoa Fora Escopo" not in report_text
    assert "99123" not in report_text
    assert "99456" not in report_text

    report = json.loads(report_text)
    assert report["empresa"] == 6
    assert report["data_base_homologacao"] == "2026-11-30"
    assert report["resumo"]["total_registros_ferias"] == 3
    assert report["resumo"]["vinculos_distintos_com_periodos"] == 2
    assert report["resumo"]["vinculos_com_multiplos_periodos"] == 1
    assert report["resumo"]["nulos_e_zeros"]["dias_gozados"] == {"null": 1, "zero": 1, "nonzero": 1}
    assert report["resumo"]["nulos_e_zeros"]["dias_abono"] == {"null": 2, "zero": 1, "nonzero": 0}


class _FakeResult:
    def __init__(self, rows):
        self._rows = list(rows)

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchmany(self, n):
        return list(self._rows[:n])


class _FakeCursor:
    def __init__(self, log, *, fail_fk=False):
        self.log = log
        self._current = []
        self._fail_fk = fail_fk

    def execute(self, sql, params=()):
        norm = " ".join(sql.split()).upper()
        assert norm.startswith("SELECT "), f"Apenas SELECT permitido: {norm}"
        assert "SET OPTION" not in norm and "SET TEMPORARY" not in norm
        self.log.append((norm, params))
        if "GROUP BY SITUACAO" in norm:
            self._current = [
                (1, 5, 5, 0, 0, 0, 5, 0, 5, 0),
                (3, 4, 3, 0, 0, 0, 0, 0, 4, 0),
            ]
        elif "COUNT(DISTINCT I_EMPREGADOS)" in norm:
            self._current = [(9, 5)]
        else:
            self._current = []

    def fetchone(self):
        return self._current[0] if self._current else None

    def fetchall(self):
        return list(self._current)

    def tables(self, table=None, schema=None):
        candidates = [
            ("db", "bethadba", "FOFERIAS_AQUISITIVOS", "TABLE"),
            ("db", "bethadba", "FOEMPREGADOS", "TABLE"),
            ("db", "bethadba", "FOPROG_FERIAS", "TABLE"),
            ("db", "bethadba", "FOAFASTAMENTOS", "TABLE"),
        ]
        if table and "%" not in table:
            return _FakeResult([c for c in candidates if c[2] == table.upper()])
        token = (table or "").strip("%").upper()
        return _FakeResult([c for c in candidates if token in c[2]])

    def columns(self, table=None, schema=None):
        cols = {
            "FOFERIAS_AQUISITIVOS": [
                ("db", "bethadba", "FOFERIAS_AQUISITIVOS", "CODI_EMP", 4, "unsigned int", 10, 4, 0, 10, 0, None, None, 4, None, 4, 1),
                ("db", "bethadba", "FOFERIAS_AQUISITIVOS", "DIAS_DIREITO", 2, "numeric()", 5, 2, 0, 10, 1, None, None, 5, None, 2, 2),
            ],
            "FOEMPREGADOS": [
                ("db", "bethadba", "FOEMPREGADOS", "CODI_EMP", 4, "INTEGER", 10, 4, 0, 10, 0, None, None, 4, None, 4, 1),
                ("db", "bethadba", "FOEMPREGADOS", "ADMISSAO", 91, "DATE", 10, 6, 0, None, 1, None, None, 9, 3, None, 2),
            ],
            "FOPROG_FERIAS": [
                ("db", "bethadba", "FOPROG_FERIAS", "CODI_EMP", 4, "INTEGER", 10, 4, 0, 10, 0, None, None, 4, None, 4, 1),
                ("db", "bethadba", "FOPROG_FERIAS", "I_FERIAS_AQUISITIVOS", 4, "INTEGER", 10, 4, 0, 10, 0, None, None, 4, None, 4, 2),
            ],
            "FOAFASTAMENTOS": [
                ("db", "bethadba", "FOAFASTAMENTOS", "CODI_EMP", 4, "INTEGER", 10, 4, 0, 10, 0, None, None, 4, None, 4, 1),
            ],
        }
        return _FakeResult(cols.get(table, []))

    def primaryKeys(self, table=None, schema=None):
        pks = {
            "FOFERIAS_AQUISITIVOS": [
                ("db", "bethadba", "FOFERIAS_AQUISITIVOS", "CODI_EMP", 1),
                ("db", "bethadba", "FOFERIAS_AQUISITIVOS", "I_EMPREGADOS", 2),
                ("db", "bethadba", "FOFERIAS_AQUISITIVOS", "I_FERIAS_AQUISITIVOS", 3),
            ],
        }
        return _FakeResult(pks.get(table, []))

    def foreignKeys(self, **kwargs):
        if self._fail_fk:
            raise RuntimeError("ODBC catalog failure secret detail")
        if kwargs.get("foreignTable") == "FOPROG_FERIAS" or kwargs.get("table") == "FOFERIAS_AQUISITIVOS":
            return _FakeResult([
                ("db", "bethadba", "FOFERIAS_AQUISITIVOS", "CODI_EMP", None, "bethadba", "FOPROG_FERIAS", "CODI_EMP_FK", 1, 1, 1, None, "PK_AQ"),
                ("db", "bethadba", "FOFERIAS_AQUISITIVOS", "I_FERIAS_AQUISITIVOS", None, "bethadba", "FOPROG_FERIAS", "I_AQUIS_FK", 2, 1, 1, None, "PK_AQ"),
            ])
        return _FakeResult([])

    def close(self):
        pass


class _FakeConnection:
    def __init__(self, *, fail_fk=False):
        self.log = []
        self.fail_fk = fail_fk

    def cursor(self):
        return _FakeCursor(self.log, fail_fk=self.fail_fk)


def test_script2_success_company6_priority_odbc_types_null_fk_and_orientation():
    script2 = _load("scripts/homologacao/diagnose_ferias_sqlanywhere17.py", "diagnose_ferias_sqlanywhere17")
    with pytest.raises(ValueError):
        script2.inputs("1", "2026-11-30")
    assert script2.inputs("6", "2026-11-30")[0] == 6

    conn = _FakeConnection()
    report = script2.collect_ferias_metadata(conn, company=6, reference_date="2026-11-30")

    assert report["escopo_temporal"] == "referencia_documental_sem_filtro_temporal_nas_consultas_agregadas"
    assert report["completude"] == "SEM_TRUNCAMENTO_DETECTADO"
    assert all(params == (6,) for _, params in conn.log)

    names = [obj["nome"] for obj in report["objetos_catalogo"]]
    # Prioridade: exatas e férias/programação antes de afastamentos
    assert names.index("FOPROG_FERIAS") < names.index("FOAFASTAMENTOS")

    by_name = {obj["nome"]: obj for obj in report["objetos_catalogo"]}
    assert [c["tipo"] for c in by_name["FOFERIAS_AQUISITIVOS"]["colunas"]] == ["UNSIGNED INT", "NUMERIC()"]

    # FK de entrada em FOFERIAS_AQUISITIVOS: origem=FOPROG_FERIAS (I_AQUIS_FK) -> destino=FOFERIAS_AQUISITIVOS (I_FERIAS_AQUISITIVOS)
    fk_in = by_name["FOFERIAS_AQUISITIVOS"]["fks"][0]
    assert fk_in["direcao"] == "ENTRADA"
    assert fk_in["nome_fk"] is None
    assert fk_in["tabela_origem"] == "FOPROG_FERIAS"
    assert fk_in["tabela_destino"] == "FOFERIAS_AQUISITIVOS"
    assert fk_in["colunas"] == [
        {"origem": "CODI_EMP_FK", "destino": "CODI_EMP"},
        {"origem": "I_AQUIS_FK", "destino": "I_FERIAS_AQUISITIVOS"},
    ]


def test_script2_catalog_failure_is_sanitized():
    script2 = _load("scripts/homologacao/diagnose_ferias_sqlanywhere17.py", "diagnose_ferias_sqlanywhere17")
    conn = _FakeConnection(fail_fk=True)
    report = script2.collect_ferias_metadata(conn, company=6, reference_date="2026-11-30")
    assert report["completude"] == "INCOMPLETA"
    assert "FALHA_CATALOGO" in report["limites_atingidos"]
    assert "secret detail" not in json.dumps(report)


def test_supervisor_enforces_defaults_for_ferias_homologacao(monkeypatch):
    sup = _load("scripts/supervise_sqlanywhere17_metadata.py", "supervise_sqlanywhere17_metadata")

    captured = {}
    monkeypatch.setattr(sup, "_hidden_console_ready", lambda: True)
    monkeypatch.setattr(sup.getpass, "getpass", lambda prompt: "segredo")
    monkeypatch.setattr(sup, "SingleExecutionLock", lambda name: type("L", (), {"name": name, "acquire": lambda self: self, "release": lambda self: None})())
    def fake_supervise(cmd, payload, timeout, **kwargs):
        captured["timeout"] = timeout
        captured["memory_limit_bytes"] = kwargs.get("memory_limit_bytes")
        return {"exit_code": 2, "motivo": "timeout", "output": ""}
    monkeypatch.setattr(sup, "supervise", fake_supervise)

    rc = sup.main([
        "--execucao-autorizada",
        "--modo", "diagnosticar-ferias-homologacao",
        "--empresa", "6",
        "--data-base", "2026-11-30",
    ])
    assert rc == 2
    assert captured["timeout"] == 30
    assert captured["memory_limit_bytes"] == 256 * 1024 * 1024


@pytest.mark.skipif(sys.platform != "win32", reason="Job Object e mutex Windows exigem win32")
def test_supervisor_real_timeout_concurrency_and_256mib_job():
    sup = _load("scripts/supervise_sqlanywhere17_metadata.py", "supervise_sqlanywhere17_metadata")

    # 1. Timeout real do supervise em processo filho sintético
    res_timeout = sup.supervise(
        [sys.executable, "-c", "import time; time.sleep(5)"],
        b"{}",
        timeout=1,
        memory_limit_bytes=256 * 1024 * 1024,
        lock_name="Local\\IBD-Test-Timeout",
    )
    assert res_timeout["motivo"] == "timeout"

    # 2. Concorrência fail-closed com SingleExecutionLock
    class _LockedMutex:
        def __init__(self, name):
            self.name = name
        def acquire(self):
            raise sup.ConcurrentExecutionError("em uso")
        def release(self):
            pass

    res_conc = sup.supervise(
        [sys.executable, "-c", "print('ok')"],
        b"{}",
        timeout=5,
        memory_limit_bytes=256 * 1024 * 1024,
        lock_factory=_LockedMutex,
    )
    assert res_conc["status"] == "INCONCLUSIVO"
    assert res_conc["motivo"] == "execucao_concorrente"

    # 3. Limite de memória 256 MiB no Job Object Windows real
    if sup.os.name == "nt":
        job = sup.Job(memory_limit_bytes=256 * 1024 * 1024)
        try:
            assert job.memory_limit() == 256 * 1024 * 1024
        finally:
            job.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Job Object e mutex Windows exigem win32")
def test_supervisor_differentiates_output_overflow_comm_failure_and_abnormal_exit():
    sup = _load("scripts/supervise_sqlanywhere17_metadata.py", "supervise_sqlanywhere17_metadata")

    def cmd(code):
        return [sys.executable, "-I", "-c", "import sys; sys.stdin.buffer.read(); " + code]

    overflow = sup.supervise(
        cmd(f"sys.stdout.buffer.write(b'x' * ({sup.MAX_OUTPUT} + 4096)); sys.stdout.flush()"),
        b"{}",
        timeout=10,
        memory_limit_bytes=256 * 1024 * 1024,
        lock_name="Local\\IBD-Test-Overflow",
    )
    assert overflow["motivo"] == "processo_ou_saida_invalida"
    assert overflow["detalhe"] == "excesso_de_saida"

    abnormal = sup.supervise(
        cmd("sys.exit(7)"),
        b"{}",
        timeout=10,
        memory_limit_bytes=256 * 1024 * 1024,
        lock_name="Local\\IBD-Test-Abnormal",
    )
    assert abnormal["motivo"] == "processo_ou_saida_invalida"
    assert abnormal["detalhe"] == "encerramento_anormal_worker"

    def broken_exchange(_proc, _payload, _deadline):
        raise sup.CommunicationFailureError("pipe quebrado")

    comm = sup.supervise(
        cmd("print('ok')"),
        b"{}",
        timeout=10,
        memory_limit_bytes=256 * 1024 * 1024,
        exchange=broken_exchange,
        lock_name="Local\\IBD-Test-Comm",
    )
    assert comm["motivo"] == "processo_ou_saida_invalida"
    assert comm["detalhe"] == "falha_comunicacao"


def test_script2_voluminous_catalog_over_128kib_is_pruned_below_96kib():
    script2 = _load("scripts/homologacao/diagnose_ferias_sqlanywhere17.py", "diagnose_ferias_sqlanywhere17")

    class _VoluminousCursor(_FakeCursor):
        def tables(self, table=None, schema=None):
            objs = [
                ("db", "bethadba", "FOFERIAS_AQUISITIVOS", "TABLE"),
                ("db", "bethadba", "FOEMPREGADOS", "TABLE"),
                ("db", "bethadba", "FOPROG_FERIAS", "TABLE"),
            ] + [
                ("db", "bethadba", f"FOAFASTAMENTOS_EXTRA_{i:02d}", "TABLE")
                for i in range(1, 30)
            ]
            if table and "%" not in table:
                return _FakeResult([c for c in objs if c[2] == table.upper()])
            token = (table or "").strip("%").upper()
            return _FakeResult([c for c in objs if token in c[2]])

        def columns(self, table=None, schema=None):
            return _FakeResult([
                ("db", "bethadba", table, f"COLUNA_EXTENSA_CATALOGO_{i:03d}_DETALHADA", 12, "VARCHAR(100)", 100, 100, 0, None, 1, None, None, 12, None, 100, i)
                for i in range(1, 140)
            ])

    class _VoluminousConn:
        def __init__(self):
            self.log = []

        def cursor(self):
            return _VoluminousCursor(self.log)

    report = script2.collect_ferias_metadata(_VoluminousConn(), company=6, reference_date="2026-11-30")
    encoded = json.dumps(report, ensure_ascii=True, sort_keys=True).encode("utf-8")
    assert len(encoded) <= 96 * 1024
    assert report["completude"] == "INCOMPLETA"
    assert "SAIDA_TRUNCADA" in report["limites_atingidos"]
    names = [o["nome"] for o in report["objetos_catalogo"]]
    assert "FOFERIAS_AQUISITIVOS" in names
    assert "FOEMPREGADOS" in names
