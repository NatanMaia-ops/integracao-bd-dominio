"""Descoberta isolada com dados sintéticos; nenhum SQL Anywhere é usado."""

import sqlite3
from unittest.mock import MagicMock

import pytest

from integracao_bd_dominio.extractor import _discover_companies


@pytest.fixture
def catalog():
    connection = sqlite3.connect(":memory:")
    connection.execute("ATTACH DATABASE ':memory:' AS bethadba")
    connection.execute("CREATE TABLE bethadba.geempre(codi_emp, nome_emp)")
    yield connection
    connection.close()


@pytest.mark.parametrize("rows", [[(7, "Empresa sintética")], [(5, "C"), (1, "A"), (3, "B")]])
def test_sorted_batches_and_caller_transaction(catalog, rows):
    catalog.executemany("INSERT INTO bethadba.geempre VALUES (?, ?)", rows)
    assert catalog.in_transaction
    statements = []
    catalog.set_trace_callback(statements.append)
    result = _discover_companies(catalog, batch_size=1)
    assert result == [{"codi_emp": key, "nome_emp": name} for key, name in sorted(rows)]
    assert catalog.in_transaction
    assert len(statements) == 2 and all("bethadba.geempre" in s for s in statements)
    catalog.rollback()
    assert catalog.execute("SELECT COUNT(*) FROM bethadba.geempre").fetchone()[0] == 0


@pytest.mark.parametrize("rows", [
    [(1, "A"), (1, "B")],
    [(-1, "A")], [(None, "A")], [(1.5, "A")], [("1", "A")],
    [(1, None)], [(1, 9)], [(1, "x" * 513)],
])
def test_invalid_ids_names_or_duplicates_are_rejected(catalog, rows):
    catalog.executemany("INSERT INTO bethadba.geempre VALUES (?, ?)", rows)
    with pytest.raises(ValueError):
        _discover_companies(catalog, batch_size=1)


def test_empty_and_configured_limit_fail_closed(catalog, monkeypatch):
    with pytest.raises(ValueError, match="vazio"):
        _discover_companies(catalog)
    catalog.executemany("INSERT INTO bethadba.geempre VALUES (?, ?)", [(1, "A"), (2, "B")])
    monkeypatch.setenv("IBD_MAX_COMPANIES", "1")
    with pytest.raises(ValueError, match="Limite"):
        _discover_companies(catalog)


@pytest.mark.parametrize("batch_size", [0, -1, 1001, True, 1.5])
def test_invalid_batch_rejected_before_query(batch_size):
    connection = MagicMock()
    with pytest.raises(ValueError):
        _discover_companies(connection, batch_size=batch_size)
    connection.cursor.assert_not_called()


@pytest.mark.parametrize("count,batches", [
    (2, [[(1, "A")], []]),
    (1, [[(1, "A")], [(2, "B")]]),
    (2, [[(2, "B")], [(1, "A")]]),
    (2, [[(1, "A")], RuntimeError("synthetic interruption")]),
])
def test_incomplete_unordered_and_interrupted_reads_return_no_partial_result(count, batches):
    connection = MagicMock()
    cursor = connection.cursor.return_value
    cursor.fetchone.return_value = (count,)
    cursor.description = [("codi_emp",), ("nome_emp",)]
    cursor.fetchmany.side_effect = batches
    result = None
    with pytest.raises((ValueError, RuntimeError)):
        result = _discover_companies(connection, batch_size=1)
    assert result is None
    cursor.close.assert_called_once()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_invalid_count_or_missing_metadata_fail_and_close():
    connection = MagicMock()
    cursor = connection.cursor.return_value
    cursor.fetchone.return_value = (True,)
    with pytest.raises(ValueError):
        _discover_companies(connection)
    cursor.close.assert_called_once()
    cursor.reset_mock()
    cursor.fetchone.return_value = (1,)
    cursor.description = None
    with pytest.raises(ValueError):
        _discover_companies(connection)
    cursor.close.assert_called_once()


def test_cancellation_closes_cursor_without_touching_transaction():
    connection = MagicMock()
    cursor = connection.cursor.return_value
    cursor.fetchone.return_value = (2,)
    cursor.description = [("codi_emp",), ("nome_emp",)]
    cursor.fetchmany.side_effect = [[(1, "A")], KeyboardInterrupt()]
    with pytest.raises(KeyboardInterrupt):
        _discover_companies(connection, batch_size=1)
    cursor.close.assert_called_once()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()
