"""Exercita o fluxo semântico com conexões exclusivamente simuladas."""
import importlib.util
from pathlib import Path
from datetime import date
from unittest.mock import Mock

import pytest
from test_verify_sqlanywhere17_metadata import module as verifier, Connection, Cursor

PATH = Path(__file__).resolve().parents[1] / "scripts" / "verify_sqlanywhere17_semantic.py"
spec = importlib.util.spec_from_file_location("semantic", PATH)
semantic = importlib.util.module_from_spec(spec)
spec.loader.exec_module(semantic)


class CatalogCursor:
    def __init__(self, connection):
        self.connection = connection
        self.rows = []
    def tables(self, **kwargs):
        self.rows = [(None, "bethadba", "foafastamentos_tipos", "TABLE")] if self.connection.exists else []
        return self
    def columns(self, **kwargs):
        self.rows = [(None, "bethadba", "foafastamentos_tipos", n, None, t) for n, t in self.connection.columns]
        return self
    def execute(self, sql, params):
        self.connection.calls.append((sql, params))
        if self.connection.fail:
            raise RuntimeError("fixture_secret")
        self.rows = self.connection.code_rows if sql == semantic.CODE_SQL else self.connection.count_rows
        return self
    def fetchmany(self, size):
        return self.rows[:size]
    def close(self):
        self.connection.catalog_closed = True


class Fake(Connection):
    def __init__(self):
        super().__init__()
        self.identity = ("engine", "banco", r"C:\dados\base.db", "EXTERNO", "SharedMemory")
        self.exists, self.fail, self.catalog_closed = True, False, False
        self.columns = [("i_afastamentos", "integer"), ("descricao", "varchar"), ("company_id", "integer")]
        self.code_rows, self.count_rows, self.calls = [(9, 3, 1)], [(0, 2), (2, 1)], []
    def semantic_cursor(self):
        return CatalogCursor(self)


def collect(connection):
    return semantic.collect(connection, verifier, 17, date(2026, 1, 15))


def test_inputs():
    assert semantic.inputs("17", "2026-01-15") == (17, date(2026, 1, 15))
    for company, day in [("0", "2026-01-15"), ("-1", "2026-01-15"), ("1", "2026-1-1"), ("1", "2026-02-30"), (None, "2026-01-15")]:
        with pytest.raises((ValueError, TypeError)):
            semantic.inputs(company, day)


def test_aggregates_scoped_and_no_descriptions():
    connection = Fake()
    connection.cursor = connection.semantic_cursor
    report = collect(connection)
    assert report["codigos"] == {"estado": "executada_com_resultados", "linhas": [[9, 3, 1]]}
    assert report["vigencias"] == {"estado": "executada_com_resultados", "linhas": [[0, 2], [2, 1]]}
    assert len(connection.calls) == 2 and connection.catalog_closed
    assert all(params == (date(2026, 1, 15), date(2026, 1, 15), 17) for _, params in connection.calls)
    assert all("descricao" not in sql.lower() and "company_id" not in sql.lower() for sql, _ in connection.calls)


@pytest.mark.parametrize("missing", ["table", "column", "type"])
def test_missing_catalog_stops_aggregates(missing):
    connection = Fake()
    connection.cursor = connection.semantic_cursor
    if missing == "table": connection.exists = False
    if missing == "column": connection.columns.pop(1)
    if missing == "type": connection.columns[1] = ("descricao", "blob")
    result = collect(connection)
    assert not semantic.validate(result) and not connection.calls
    assert result["codigos"] == {"estado": "nao_executada", "linhas": []}


@pytest.mark.parametrize("company_type", ["blob", None])
def test_company_id_incompatible_does_not_block_scoped_aggregates(company_type):
    connection = Fake()
    connection.cursor = connection.semantic_cursor
    connection.columns[-1] = ("company_id", company_type)
    result = collect(connection)
    assert result["catalogo"]["company_id"] == "incompativel"
    assert semantic.validate(result) and len(connection.calls) == 2
    assert all(params[2] == 17 and "descricao" not in sql.lower() and "company_id" not in sql.lower() for sql, params in connection.calls)


def test_empty_aggregates_are_explicit():
    connection = Fake()
    connection.cursor = connection.semantic_cursor
    connection.code_rows = connection.count_rows = []
    result = collect(connection)
    assert semantic.validate(result)
    assert result["codigos"] == result["vigencias"] == {"estado": "executada_sem_linhas", "linhas": []}


def test_rejects_inconsistent_aggregate_state():
    connection = Fake()
    connection.cursor = connection.semantic_cursor
    result = collect(connection)
    result["codigos"]["estado"] = "executada_sem_linhas"
    with pytest.raises(ValueError):
        semantic.validate(result)
    result["codigos"]["estado"] = "executada_com_resultados"
    result["codigos"]["extra"] = "synthetic"
    with pytest.raises(ValueError):
        semantic.validate(result)


@pytest.mark.parametrize("kind", ["limit", "sql", "extra"])
def test_rejects_invalid_results(kind):
    connection = Fake()
    connection.cursor = connection.semantic_cursor
    if kind == "limit": connection.code_rows = [(1, 1, 1)] * (semantic.LIMIT + 1)
    if kind == "sql": connection.fail = True
    if kind == "extra":
        with pytest.raises(ValueError): semantic.validate({"catalogo": {}, "codigos": [], "vigencias": [], "secret": "x"})
    else:
        with pytest.raises((ValueError, RuntimeError)): collect(connection)
        assert connection.catalog_closed


@pytest.mark.parametrize("problem", ["identity", "protocol", "usuario"])
def test_guard_before_semantic(monkeypatch, problem):
    monkeypatch.delenv("SQLCONNECT", raising=False)
    connection = Fake()
    if problem == "identity": connection.identity = ("engine", "banco", "other", "EXTERNO", "SharedMemory")
    if problem == "protocol": connection.identity = ("engine", "banco", r"C:\dados\base.db", "EXTERNO", "TCPIP")
    if problem == "usuario": connection.identity = ("engine", "banco", r"C:\dados\base.db", "OUTRO", "SharedMemory")
    collector = Mock()
    with pytest.raises(verifier.ShmemFailure):
        verifier.run_shmem(lambda *_a, **_k: connection, server="engine", database="banco", file_identity=r"C:\dados\base.db", uid="EXTERNO", pwd="synthetic", _collector=collector)
    collector.assert_not_called()
    assert connection.rolled_back and connection.closed


def test_semantic_failure_still_cleans(monkeypatch):
    monkeypatch.delenv("SQLCONNECT", raising=False)
    connection = Fake()
    def fail(_connection): raise RuntimeError("fixture_secret")
    with pytest.raises(verifier.ShmemFailure) as error:
        verifier.run_shmem(lambda *_a, **_k: connection, server="engine", database="banco", file_identity=r"C:\dados\base.db", uid="EXTERNO", pwd="synthetic", _collector=fail)
    assert error.value.code == "consulta_metadados_falhou" and connection.rolled_back and connection.closed
