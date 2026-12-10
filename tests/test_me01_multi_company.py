"""Testes da ME-01: configuração e extração de múltiplas empresas autorizadas."""

from datetime import date
import sqlite3

import pytest

from integracao_bd_dominio import extractor
from integracao_bd_dominio.config import parse_extraction_companies
from scripts import extract_sqlanywhere17_isolated as isolated_core


def _build_multi_company_db(*, include_company_2: bool = True) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute("ATTACH DATABASE ':memory:' AS bethadba")
    for sql in (
        "CREATE TABLE bethadba.geempre (codi_emp INTEGER, nome_emp TEXT, cgce_emp TEXT)",
        "CREATE TABLE bethadba.fofiliais (codi_emp INTEGER, i_filiais INTEGER, nome TEXT)",
        "CREATE TABLE bethadba.foempregados (codi_emp INTEGER, i_filiais INTEGER, i_empregados INTEGER, nome TEXT, matricula TEXT, admissao TEXT)",
        "CREATE TABLE bethadba.FOAFASTAMENTOS (codi_emp INTEGER, i_empregados INTEGER, I_AFASTAMENTOS INTEGER, DATA_REAL TEXT, DATA_FIM TEXT)",
        "CREATE TABLE bethadba.FOFERIAS_AQUISITIVOS (codi_emp INTEGER, I_EMPREGADOS INTEGER, I_FERIAS_AQUISITIVOS INTEGER, DATA_INICIO TEXT, DATA_FIM TEXT, LIMITE_PARA_GOZO TEXT, DIAS_DIREITO INTEGER, DIAS_GOZADOS INTEGER, DIAS_ABONO INTEGER, SITUACAO TEXT)",
        "CREATE TABLE bethadba.FOEMPREGADOS_ATESTADOS_OCUPACIONAIS (codi_emp INTEGER, I_EMPREGADOS INTEGER, I_ATESTADO_OCUPACIONAL INTEGER, DATA TEXT, TIPO TEXT, DATA_VENCIMENTO TEXT)",
        "CREATE TABLE bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR (codi_emp INTEGER, I_EMPREGADOS INTEGER, SEQUENCIAL INTEGER, DATA_ASO TEXT, TIPO_ASO TEXT, VENCIMENTO_ASO TEXT)",
    ):
        conn.execute(sql)

    for company in (1, 2, 3):
        if company == 2 and not include_company_2:
            continue
        conn.execute("INSERT INTO bethadba.geempre (codi_emp, nome_emp) VALUES (?, ?)", (company, f"Empresa Sintetica {company}"))
        conn.execute("INSERT INTO bethadba.fofiliais VALUES (?, 1, 'Matriz')", (company,))
        conn.execute(
            "INSERT INTO bethadba.foempregados VALUES (?, 1, ?, ?, ?, '2025-01-10')",
            (company, 100 + company, f"Pessoa {company}", f"M{company}"),
        )
        conn.execute(
            "INSERT INTO bethadba.FOFERIAS_AQUISITIVOS VALUES (?, ?, 1, NULL, NULL, '2026-12-31', 30, 0, 0, 'A')",
            (company, 100 + company),
        )
        conn.execute(
            "INSERT INTO bethadba.FOEMPREGADOS_ATESTADOS_OCUPACIONAIS VALUES (?, ?, 1, '2026-01-01', '1', '2027-01-01')",
            (company, 100 + company),
        )
        conn.execute(
            "INSERT INTO bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR VALUES (?, ?, 1, '2026-01-01', '1', '2027-01-01')",
            (company, 100 + company),
        )
    return conn


def test_parse_extraction_companies_formats_and_validation():
    assert parse_extraction_companies("[1, 2, 3]") == (1, 2, 3)
    assert parse_extraction_companies("1, 2, 3") == (1, 2, 3)
    assert parse_extraction_companies("7") == (7,)
    assert parse_extraction_companies(7) == (7,)
    assert parse_extraction_companies([10, 20]) == (10, 20)

    for invalid in ("", "[]", "1, 1", "-1", "1, abc", "[true]"):
        with pytest.raises(ValueError, match="Escopo"):
            parse_extraction_companies(invalid)


def test_extract_three_synthetic_companies_and_preserve_single_company():
    db = _build_multi_company_db(include_company_2=True)
    try:
        single = extractor.extract_snapshot(
            db,
            approved_companies=(1,),
            snapshot_version=3,
            fonte_aso="monitoramento_saude",
            reference_date=date(2026, 12, 9),
        )
        assert [c["codi_emp"] for c in single["companies"]] == [1]

        multi = extractor.extract_snapshot(
            db,
            approved_companies=(1, 2, 3),
            snapshot_version=3,
            fonte_aso="monitoramento_saude",
            reference_date=date(2026, 12, 9),
        )
        assert [c["codi_emp"] for c in multi["companies"]] == [1, 2, 3]
        assert {e["codi_emp"] for e in multi["employees"]} == {1, 2, 3}
        assert {v["codi_emp"] for v in multi["vacations"]} == {1, 2, 3}
        assert {c["codi_emp"] for c in multi["certificates"]} == {1, 2, 3}
    finally:
        db.close()


def test_isolated_company_failure_allows_remaining_companies_to_continue(monkeypatch):
    # Cenário 1: empresa 2 ausente no catálogo geempre; empresas 1 e 3 continuam
    db_missing = _build_multi_company_db(include_company_2=False)
    try:
        with pytest.raises(ValueError, match="Empresa aprovada ausente"):
            extractor.extract_snapshot(db_missing, approved_companies=(1, 2, 3))

        snap, failures = extractor.extract_snapshot(
            db_missing,
            approved_companies=(1, 2, 3),
            snapshot_version=3,
            fonte_aso="monitoramento_saude",
            reference_date=date(2026, 12, 9),
            isolate_company_failures=True,
            return_failures=True,
        )
        assert [c["codi_emp"] for c in snap["companies"]] == [1, 3]
        assert {e["codi_emp"] for e in snap["employees"]} == {1, 3}
        assert failures == {2: "ValueError"}
    finally:
        db_missing.close()

    # Cenário 2: falha transitória/SQL apenas na empresa 2
    db_full = _build_multi_company_db(include_company_2=True)
    orig_list_employees = extractor.list_employees

    def failing_company_2(connection, **kwargs):
        if kwargs.get("codi_emp") == 2:
            raise RuntimeError("falha simulada na empresa 2")
        return orig_list_employees(connection, **kwargs)

    monkeypatch.setattr(extractor, "list_employees", failing_company_2)
    try:
        snap, failures = extractor.extract_snapshot(
            db_full,
            approved_companies=(1, 2, 3),
            isolate_company_failures=True,
            return_failures=True,
        )
        assert [c["codi_emp"] for c in snap["companies"]] == [1, 3]
        assert failures == {2: "RuntimeError"}

        # Se todas as empresas falharem, falha explicitamente
        with pytest.raises(ValueError, match="Nenhuma empresa autorizada"):
            extractor.extract_snapshot(
                db_full,
                approved_companies=(2,),
                isolate_company_failures=True,
            )
    finally:
        db_full.close()


def test_double_read_isolated_core_supports_partial_multi_company_recovery(monkeypatch):
    class FakeVerifier:
        class ShmemFailure(Exception):
            def __init__(self, code, cleanup="none"):
                super().__init__(code)
                self.code = code
                self.cleanup = cleanup

        @staticmethod
        def run_shmem(connect, *, server, database, file_identity, uid, pwd, _collector):
            conn = connect(server=server, database=database, file_identity=file_identity, uid=uid, pwd=pwd)
            try:
                return _collector(conn)
            finally:
                conn.close()

    monkeypatch.setattr(isolated_core, "observe_connection_state", lambda conn: {"autocommit": False, "isolation": 1})
    connections = []

    def connect(**kwargs):
        conn = _build_multi_company_db(include_company_2=False)
        connections.append(conn)
        return conn

    snap = isolated_core.extract_after_guard(
        FakeVerifier(),
        connect,
        companies=(1, 2, 3),
        server="SRV",
        database="DB",
        file_identity="ID",
        uid="U",
        pwd="P",
        reference_date=date(2026, 12, 9),
        snapshot_version=3,
        fonte_aso="monitoramento_saude",
        pass_interval_seconds=0.0,
        isolate_company_failures=True,
    )
    assert len(connections) == 2
    assert [c["codi_emp"] for c in snap["companies"]] == [1, 3]
