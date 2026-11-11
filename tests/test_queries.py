from unittest.mock import MagicMock

import pytest

from integracao_bd_dominio.queries import (
    execute_query,
    execute_query_as_dicts,
    rows_to_dicts,
)


def test_execute_query_returns_rows():
    fake_connection = MagicMock()
    fake_cursor = fake_connection.cursor.return_value

    expected_rows = [
        ("Ana", "2026-11-15"),
        ("Carlos", "2026-12-10"),
    ]

    fake_cursor.fetchall.return_value = expected_rows

    sql = """
        SELECT nome, data_vencimento
        FROM documentos
        WHERE data_vencimento <= ?"""

    parameters = ("2026-12-31",)

    result = execute_query(
        fake_connection,
        sql,
        parameters,
    )

    assert result == expected_rows

    fake_cursor.execute.assert_called_once_with(sql, parameters)

    fake_cursor.close.assert_called_once()


def test_execute_query_closes_cursor_on_error():
    fake_connection = MagicMock()
    fake_cursor = fake_connection.cursor.return_value

    fake_cursor.execute.side_effect = RuntimeError("Erro simulado na consulta SQL")

    sql = "SELECT nome FROM funcionarios"

    with pytest.raises(RuntimeError, match="Erro simulado"):
        execute_query(fake_connection, sql)

    fake_cursor.close.assert_called_once()
    fake_cursor.fetchall.assert_not_called()


def test_rows_to_dicts():
    column_names = ["nome", "data_vencimento"]

    rows = [
        ("Ana", "2026-11-15"),
        ("Carlos", "2026-12-10"),
    ]

    result = rows_to_dicts(column_names, rows)

    assert result == [
        {
            "nome": "Ana",
            "data_vencimento": "2026-11-15",
        },
        {
            "nome": "Carlos",
            "data_vencimento": "2026-12-10",
        },
    ]


def test_rows_to_dicts_with_empty_rows():
    column_names = ["nome", "data_vencimento"]

    result = rows_to_dicts(column_names, [])

    assert result == []


def test_rows_to_dicts_rejects_missing_values():
    column_names = ["nome", "data_vencimento"]

    rows = [
        ("Carlos",),
    ]

    with pytest.raises(ValueError):
        rows_to_dicts(column_names, rows)


def test_rows_to_dicts_rejects_duplicate_columns():
    column_names = ["nome", "nome"]

    rows = [
        ("Carlos", "Carlos Silva"),
    ]

    with pytest.raises(ValueError):
        rows_to_dicts(column_names, rows)


def test_execute_query_as_dicts_returns_named_columns():
    fake_connection = MagicMock()
    fake_cursor = fake_connection.cursor.return_value

    fake_cursor.description = [
        ("nome", None, None, None, None, None, None),
        ("data_vencimento", None, None, None, None, None, None),
    ]

    fake_cursor.fetchall.return_value = [
        ("Ana", "2026-11-15"),
        ("Carlos", "2026-12-10"),
    ]

    sql = """
        SELECT nome, data_vencimento
        FROM documentos
        WHERE data_vencimento <= ?"""

    parameters = ("2026-12-31",)

    result = execute_query_as_dicts(
        fake_connection,
        sql,
        parameters,
    )

    assert result == [
        {"nome": "Ana", "data_vencimento": "2026-11-15"},
        {"nome": "Carlos", "data_vencimento": "2026-12-10"},
    ]

    fake_cursor.execute.assert_called_once_with(
        sql,
        parameters,
    )

    fake_cursor.close.assert_called_once()


def test_execute_query_as_dicts_rejects_missing_description():
    fake_connection = MagicMock()
    fake_cursor = fake_connection.cursor.return_value

    fake_cursor.description = None

    with pytest.raises(ValueError, match="metadados"):
        execute_query_as_dicts(
            fake_connection,
            "SELECT nome FROM documentos",
        )

    fake_cursor.fetchall.assert_not_called()
    fake_cursor.close.assert_called_once()


def test_execute_query_as_dicts_closes_cursor_on_error():
    fake_connection = MagicMock()
    fake_cursor = fake_connection.cursor.return_value

    fake_cursor.execute.side_effect = RuntimeError("Erro simulado na consulta")

    with pytest.raises(RuntimeError, match="Erro simulado"):
        execute_query_as_dicts(
            fake_connection,
            "SELECT nome FROM funcionarios",
        )

    fake_cursor.fetchall.assert_not_called()
    fake_cursor.close.assert_called_once()
