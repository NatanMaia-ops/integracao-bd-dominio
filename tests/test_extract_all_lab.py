"""Integração local da descoberta com dupla leitura independente, sem envio."""

from datetime import date

import pytest

from integracao_bd_dominio import extractor
from integracao_bd_dominio.consistent import DoubleReadInconclusiveError
from test_extraction_scope import db


class Cursor:
    def __init__(self, connection):
        self.parent = connection
        self.cursor = connection.db.cursor()
        self.isolation = False

    def execute(self, sql, parameters=()):
        self.parent.sql.append(sql)
        self.isolation = "CONNECTION_PROPERTY('isolation_level')" in sql
        if not self.isolation:
            self.cursor.execute(sql, parameters)
        return self

    @property
    def description(self):
        return self.cursor.description

    def fetchone(self):
        return (self.parent.isolation,) if self.isolation else self.cursor.fetchone()

    def fetchmany(self, size):
        return self.cursor.fetchmany(size)

    def close(self):
        self.cursor.close()


class Connection:
    def __init__(self, db, isolation="read committed", autocommit=False):
        self.db = db
        self.isolation = isolation
        self.sql = []
        self.attrs = []
        self.rolled_back = False
        self.closed = False
        self.autocommit = autocommit

    def cursor(self):
        return Cursor(self)

    def set_attr(self, key, value):
        self.attrs.append((key, value))
        raise AssertionError("set_attr proibido")

    def rollback(self):
        self.rolled_back = True
        self.db.rollback()

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def all_mode(monkeypatch):
    monkeypatch.setenv("IBD_EXTRACTION_SCOPE_MODE", "all")
    monkeypatch.delenv("IBD_EXTRACTION_COMPANIES", raising=False)


@pytest.mark.parametrize("companies", [(1,), (1, 2, 3)])
@pytest.mark.parametrize("version", [1, 2])
def test_all_lab_uses_double_read_and_complete_snapshot(db, companies, version):
    for table in ("geempre", "foempregados", "fofiliais", "FOAFASTAMENTOS", "FOFERIAS_AQUISITIVOS", "FOEMPREGADOS_ATESTADOS_OCUPACIONAIS"):
        for company in {1, 2, 3} - set(companies):
            db.execute(f"DELETE FROM bethadba.{table} WHERE codi_emp=?", (company,))
    db.execute("INSERT INTO bethadba.geempre (codi_emp, nome_emp) VALUES (9, 'Empresa sem empregados')")
    db.commit()
    opened = []

    def factory():
        conn = Connection(db)
        opened.append(conn)
        return conn

    result = extractor._extract_all_consistently_for_lab(
        factory, reference_date=date(2026, 1, 1), snapshot_version=version, pass_interval_seconds=0.0,
    )
    assert {row["codi_emp"] for row in result["companies"]} == set(companies) | {9}
    assert {row["codi_emp"] for row in result["employees"]} == set(companies)
    assert result["version"] == version
    assert len(opened) == 2
    for conn in opened:
        assert conn.rolled_back and conn.closed
        assert conn.attrs == []
        assert sum("CONNECTION_PROPERTY('isolation_level')" in sql for sql in conn.sql) == 1
        assert sum("SELECT COUNT(*) FROM bethadba.geempre" == sql for sql in conn.sql) == 2


def test_single_connection_is_rejected_without_fallback(db):
    connection = Connection(db)
    with pytest.raises(DoubleReadInconclusiveError) as raised:
        extractor._extract_all_consistently_for_lab(connection)
    assert raised.value.code == "conexao_unica_nao_suportada"


def test_catalog_change_during_round_rejected(db, monkeypatch):
    original = extractor._discover_companies

    def altered(connection):
        rows = original(connection)
        if len(rows) == 3:
            connection.db.execute("INSERT INTO bethadba.geempre (codi_emp, nome_emp) VALUES (4, 'Novo')")
        return rows

    monkeypatch.setattr(extractor, "_discover_companies", altered)
    opened = []
    with pytest.raises(DoubleReadInconclusiveError) as raised:
        extractor._extract_all_consistently_for_lab(lambda: (opened.append(Connection(db)) or opened[-1]))
    assert raised.value.code == "passada_1_falhou"
    assert len(opened) == 1 and opened[0].rolled_back and opened[0].closed


def test_extraction_count_failure_and_limit_reject_whole_snapshot(db, monkeypatch):
    original = extractor._count
    monkeypatch.setattr(
        extractor, "_count",
        lambda conn, table, company: original(conn, table, company) + (table == "foempregados" and company == 2),
    )
    opened = []
    with pytest.raises(DoubleReadInconclusiveError) as raised:
        extractor._extract_all_consistently_for_lab(lambda: (opened.append(Connection(db)) or opened[-1]))
    assert raised.value.code == "passada_1_falhou"
    assert len(opened) == 1 and opened[0].rolled_back and opened[0].closed


def test_company_limit_fails_before_snapshot(db, monkeypatch):
    monkeypatch.setenv("IBD_MAX_COMPANIES", "2")
    opened = []
    with pytest.raises(DoubleReadInconclusiveError) as raised:
        extractor._extract_all_consistently_for_lab(lambda: (opened.append(Connection(db)) or opened[-1]))
    assert raised.value.code == "passada_1_falhou"
    assert len(opened) == 1 and opened[0].rolled_back and opened[0].closed
