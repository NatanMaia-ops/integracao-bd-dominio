"""Integração local da descoberta com transação simulada, sem envio."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from integracao_bd_dominio import extractor
from integracao_bd_dominio.config import AllCompaniesNotImplemented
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
    def __init__(self, db, isolation="snapshot"):
        self.db = db
        self.isolation = isolation
        self.sql = []
        self.attrs = []
        self.rolled_back = False
        self.autocommit = True

    def cursor(self):
        return Cursor(self)

    def set_attr(self, key, value):
        self.attrs.append((key, value))

    def rollback(self):
        self.rolled_back = True
        self.db.rollback()


@pytest.fixture(autouse=True)
def all_mode(monkeypatch):
    monkeypatch.setenv("IBD_EXTRACTION_SCOPE_MODE", "all")
    monkeypatch.delenv("IBD_EXTRACTION_COMPANIES", raising=False)


@pytest.mark.parametrize("companies", [(1,), (1, 2, 3)])
@pytest.mark.parametrize("version", [1, 2])
def test_all_lab_uses_one_connection_and_complete_snapshot(db, companies, version):
    for table in ("geempre", "foempregados", "fofiliais", "FOAFASTAMENTOS", "FOFERIAS_AQUISITIVOS", "FOEMPREGADOS_ATESTADOS_OCUPACIONAIS"):
        for company in {1, 2, 3} - set(companies):
            db.execute(f"DELETE FROM bethadba.{table} WHERE codi_emp=?", (company,))
    # Empresa cadastrada sem empregado continua no snapshot.
    db.execute("INSERT INTO bethadba.geempre VALUES (9, 'Empresa sem empregados')")
    connection = Connection(db)
    result = extractor._extract_all_consistently_for_lab(connection, reference_date=date(2026, 1, 1), snapshot_version=version)
    assert {row["codi_emp"] for row in result["companies"]} == set(companies) | {9}
    assert {row["codi_emp"] for row in result["employees"]} == set(companies)
    assert result["version"] == version and connection.rolled_back
    assert len(connection.attrs) == 1
    assert sum("CONNECTION_PROPERTY('isolation_level')" in sql for sql in connection.sql) == 3
    assert sum("SELECT COUNT(*) FROM bethadba.geempre" == sql for sql in connection.sql) == 2


def test_isolation_failure_never_reads_companies(db):
    connection = Connection(db, isolation="read committed")
    with pytest.raises(RuntimeError, match="SNAPSHOT"):
        extractor._extract_all_consistently_for_lab(connection)
    assert connection.rolled_back
    assert not any("bethadba.geempre" in sql for sql in connection.sql)


def test_catalog_change_during_round_rejected(db, monkeypatch):
    original = extractor._discover_companies
    def altered(connection):
        rows = original(connection)
        if len(rows) == 3:
            connection.db.execute("INSERT INTO bethadba.geempre VALUES (4, 'Novo')")
        return rows
    monkeypatch.setattr(extractor, "_discover_companies", altered)
    connection = Connection(db)
    with pytest.raises(RuntimeError, match="SNAPSHOT"):
        extractor._extract_all_consistently_for_lab(connection)
    assert connection.rolled_back


def test_extraction_count_failure_and_limit_reject_whole_snapshot(db, monkeypatch):
    original = extractor._count
    monkeypatch.setattr(extractor, "_count", lambda conn, table, company: original(conn, table, company) + (table == "foempregados" and company == 2))
    connection = Connection(db)
    with pytest.raises(RuntimeError, match="SNAPSHOT"):
        extractor._extract_all_consistently_for_lab(connection)
    assert connection.rolled_back


def test_company_limit_fails_before_snapshot(db, monkeypatch):
    monkeypatch.setenv("IBD_MAX_COMPANIES", "2")
    connection = Connection(db)
    with pytest.raises(RuntimeError, match="SNAPSHOT"):
        extractor._extract_all_consistently_for_lab(connection)
    assert connection.rolled_back


@pytest.mark.parametrize("manifest", [b'{"sha256":"synthetic"}', b'invalid-manifest'])
def test_all_pending_is_preserved_and_never_sent(tmp_path, monkeypatch, manifest):
    from integracao_bd_dominio import sender
    pending = tmp_path / "pending.snapshot.json"
    pending.write_bytes(b"synthetic-pending")
    proof = tmp_path / "pending.manifest.json"
    proof.write_bytes(manifest)
    connector = MagicMock()
    transport = MagicMock()
    monkeypatch.setattr(sender, "open_remote_connection", connector)
    with pytest.raises(AllCompaniesNotImplemented):
        sender.run_sender(SimpleNamespace(approved_companies=()), transport=transport)
    assert pending.read_bytes() == b"synthetic-pending" and proof.read_bytes() == manifest
    connector.assert_not_called()
    transport.send.assert_not_called()
