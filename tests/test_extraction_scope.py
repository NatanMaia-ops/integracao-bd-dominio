"""Escopo de extração com SQL sintético em SQLite isolado em memória."""

import sqlite3
from datetime import date
from unittest.mock import MagicMock

import pytest

from integracao_bd_dominio import extractor, sync
from integracao_bd_dominio.config import (
    AllCompaniesNotImplemented, ExtractionScope, extraction_companies_from_env,
    extraction_scope_from_env, validate_extraction_companies,
)


@pytest.fixture
def db():
    connection = sqlite3.connect(":memory:")
    connection.execute("ATTACH DATABASE ':memory:' AS bethadba")
    for sql in (
        "CREATE TABLE bethadba.geempre (codi_emp INTEGER, nome_emp TEXT, cgce_emp TEXT)",
        "CREATE TABLE bethadba.fofiliais (codi_emp INTEGER, i_filiais INTEGER, nome TEXT)",
        "CREATE TABLE bethadba.foempregados (codi_emp INTEGER, i_filiais INTEGER, i_empregados INTEGER, nome TEXT, matricula TEXT, admissao TEXT)",
        "CREATE TABLE bethadba.FOAFASTAMENTOS (codi_emp INTEGER, i_empregados INTEGER, I_AFASTAMENTOS INTEGER, DATA_REAL TEXT, DATA_FIM TEXT)",
        "CREATE TABLE bethadba.FOFERIAS_AQUISITIVOS (codi_emp INTEGER, I_EMPREGADOS INTEGER, I_FERIAS_AQUISITIVOS INTEGER, DATA_INICIO TEXT, DATA_FIM TEXT, LIMITE_PARA_GOZO TEXT, DIAS_DIREITO INTEGER, DIAS_GOZADOS INTEGER, DIAS_ABONO INTEGER, SITUACAO TEXT)",
        "CREATE TABLE bethadba.FOEMPREGADOS_ATESTADOS_OCUPACIONAIS (codi_emp INTEGER, I_EMPREGADOS INTEGER, I_ATESTADO_OCUPACIONAL INTEGER, DATA TEXT, TIPO TEXT, DATA_VENCIMENTO TEXT)",
    ):
        connection.execute(sql)
    for company in (1, 2, 3):
        connection.execute("INSERT INTO bethadba.geempre (codi_emp, nome_emp) VALUES (?, ?)", (company, f"Empresa {company}"))
        connection.execute("INSERT INTO bethadba.fofiliais VALUES (?, 7, 'Filial')", (company,))
        connection.execute("INSERT INTO bethadba.foempregados VALUES (?, 7, 10, 'Pessoa', 'M', '2025-01-01')", (company,))
        connection.execute("INSERT INTO bethadba.FOAFASTAMENTOS VALUES (?, 10, 9, '2025-01-01', NULL)", (company,))
        connection.execute("INSERT INTO bethadba.FOFERIAS_AQUISITIVOS VALUES (?,10,1,NULL,NULL,NULL,30,0,0,'X')", (company,))
        connection.execute("INSERT INTO bethadba.FOEMPREGADOS_ATESTADOS_OCUPACIONAIS VALUES (?,10,1,NULL,'X',NULL)", (company,))
    yield connection
    connection.close()


@pytest.mark.parametrize("scope", [(1,), (1, 2)])
@pytest.mark.parametrize("version", [1, 2])
def test_only_approved_companies_are_queried_and_serialized(db, scope, version):
    statements = []
    db.set_trace_callback(statements.append)
    result = extractor.extract_snapshot(db, approved_companies=scope, snapshot_version=version, reference_date=date(2026, 1, 1))
    for table in ("companies", "employees", "vacations", "certificates"):
        assert {row["codi_emp"] for row in result[table]} == set(scope)
    assert all(row["i_empregados"] == 10 and row["i_filiais"] == 7 for row in result["employees"])
    assert all(row["situacao_funcional"] == ("ferias" if version == 2 else "desconhecida") for row in result["employees"])
    assert not any("= 3" in sql for sql in statements)
    counts = [sql for sql in statements if sql.lstrip().upper().startswith("SELECT COUNT(*) FROM BETHADBA.")]
    assert len(counts) == 4 * len(scope)
    assert all("WHERE codi_emp = " in sql for sql in counts)


@pytest.mark.parametrize("scope", [None, (), [], (1, 1), (-1,), (True,), ("1",), (1.0,), (1, None)])
def test_invalid_scope_rejects_before_any_sql(scope):
    connection = MagicMock()
    with pytest.raises(ValueError, match="Escopo"):
        extractor.extract_snapshot(connection, approved_companies=scope)
    connection.cursor.assert_not_called()


@pytest.mark.parametrize("raw", [None, "", "[]", "[1,1]", '["1"]', "[true]", "null", "[1,-1]", "{}"])
def test_invalid_administrative_configuration(monkeypatch, raw):
    if raw is None:
        monkeypatch.delenv("IBD_EXTRACTION_COMPANIES", raising=False)
    else:
        monkeypatch.setenv("IBD_EXTRACTION_COMPANIES", raw)
    with pytest.raises(ValueError, match="Escopo"):
        extraction_companies_from_env()


def test_missing_approved_company_and_inconsistent_count_fail_closed(db, monkeypatch):
    with pytest.raises(ValueError, match="Empresa aprovada ausente"):
        extractor.extract_snapshot(db, approved_companies=(1, 4))
    original = extractor._count
    monkeypatch.setattr(extractor, "_count", lambda conn, table, company: original(conn, table, company) + (table == "foempregados"))
    with pytest.raises(ValueError, match="contagem"):
        extractor.extract_snapshot(db, approved_companies=(1,))


def test_count_uses_bound_identifier_and_whitelisted_table():
    connection = MagicMock()
    connection.cursor.return_value.fetchone.return_value = (1,)
    assert extractor._count(connection, "foempregados", 17) == 1
    connection.cursor.return_value.execute.assert_called_once_with(
        "SELECT COUNT(*) FROM bethadba.foempregados WHERE codi_emp = ?", (17,)
    )
    with pytest.raises(ValueError):
        extractor._count(connection, "foempregados; DROP TABLE x", 17)


def test_direct_sender_requires_scope_and_rejects_unapproved_data(tmp_path):
    from test_f2_branch_projection import snapshot

    transport = MagicMock()
    with pytest.raises(ValueError, match="Escopo"):
        sync.send_snapshot(object(), transport, tmp_path, extract=lambda _: snapshot())
    with pytest.raises(ValueError, match="escopo aprovado"):
        sync.send_snapshot(object(), transport, tmp_path, extract=lambda _: snapshot(), approved_companies=(1,))
    transport.send.assert_not_called()


@pytest.mark.parametrize("mode", [None, "list"])
def test_explicit_and_legacy_modes_are_restricted_to_list(monkeypatch, mode):
    if mode is None:
        monkeypatch.delenv("IBD_EXTRACTION_SCOPE_MODE", raising=False)
    else:
        monkeypatch.setenv("IBD_EXTRACTION_SCOPE_MODE", mode)
    monkeypatch.setenv("IBD_EXTRACTION_COMPANIES", "[2,1]")
    assert extraction_scope_from_env() == ExtractionScope("list", (2, 1))
    assert extraction_companies_from_env() == (2, 1)


@pytest.mark.parametrize("mode", [None, "list"])
@pytest.mark.parametrize("raw", [None, "", "[]", "[1,1]", '["1"]', "[true]", "[1,-1]"])
def test_list_modes_reject_invalid_or_missing_scope(monkeypatch, mode, raw):
    if mode is None:
        monkeypatch.delenv("IBD_EXTRACTION_SCOPE_MODE", raising=False)
    else:
        monkeypatch.setenv("IBD_EXTRACTION_SCOPE_MODE", mode)
    if raw is None:
        monkeypatch.delenv("IBD_EXTRACTION_COMPANIES", raising=False)
    else:
        monkeypatch.setenv("IBD_EXTRACTION_COMPANIES", raw)
    with pytest.raises(ValueError):
        extraction_scope_from_env()


def test_scope_retains_thousand_company_limit(monkeypatch):
    import json
    monkeypatch.setenv("IBD_EXTRACTION_SCOPE_MODE", "list")
    monkeypatch.setenv("IBD_EXTRACTION_COMPANIES", json.dumps(list(range(1000))))
    assert len(extraction_companies_from_env()) == 1000
    monkeypatch.setenv("IBD_EXTRACTION_COMPANIES", json.dumps(list(range(1001))))
    with pytest.raises(ValueError):
        extraction_scope_from_env()


def test_all_scope_is_recognized_but_never_opens_connection(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from integracao_bd_dominio import sender

    monkeypatch.setenv("IBD_EXTRACTION_SCOPE_MODE", "all")
    monkeypatch.delenv("IBD_EXTRACTION_COMPANIES", raising=False)
    assert extraction_scope_from_env() == ExtractionScope("all", None)
    connection = MagicMock()
    monkeypatch.setattr(sender, "open_remote_connection", connection)
    with pytest.raises(AllCompaniesNotImplemented, match="descoberta.*não implementada"):
        sender.SenderSettings.from_env()
    with pytest.raises(AllCompaniesNotImplemented, match="descoberta.*não implementada"):
        sender.run_sender(SimpleNamespace(approved_companies=(1,)))
    db = MagicMock()
    transport = MagicMock()
    with pytest.raises(AllCompaniesNotImplemented):
        extractor.extract_snapshot(db, approved_companies=(1,))
    with pytest.raises(AllCompaniesNotImplemented):
        sync.send_snapshot(db, transport, tmp_path, approved_companies=(1,))
    db.cursor.assert_not_called()
    transport.send.assert_not_called()
    connection.assert_not_called()


def test_explicit_list_configuration_cannot_be_bypassed(monkeypatch):
    monkeypatch.setenv("IBD_EXTRACTION_SCOPE_MODE", "list")
    monkeypatch.setenv("IBD_EXTRACTION_COMPANIES", "[1]")
    db = MagicMock()
    with pytest.raises(ValueError, match="diverge"):
        extractor.extract_snapshot(db, approved_companies=(2,))
    db.cursor.assert_not_called()


@pytest.mark.parametrize("raw", ["", "[]", "[1]"])
def test_all_rejects_any_configured_list(monkeypatch, raw):
    monkeypatch.setenv("IBD_EXTRACTION_SCOPE_MODE", "all")
    monkeypatch.setenv("IBD_EXTRACTION_COMPANIES", raw)
    with pytest.raises(ValueError, match="incompatível"):
        extraction_scope_from_env()


@pytest.mark.parametrize("mode", ["", "ALL", " list", "other"])
def test_unknown_scope_mode_rejected(monkeypatch, mode):
    monkeypatch.setenv("IBD_EXTRACTION_SCOPE_MODE", mode)
    monkeypatch.setenv("IBD_EXTRACTION_COMPANIES", "[1]")
    with pytest.raises(ValueError, match="Modo"):
        extraction_scope_from_env()
