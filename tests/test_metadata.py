from unittest.mock import MagicMock

import pytest

from integracao_bd_dominio.metadata import list_columns, list_foreign_keys, list_tables


def test_list_tables_returns_metadata():
    fake_connection = MagicMock()
    fake_cursor = fake_connection.cursor.return_value

    fake_cursor.description = [
        ("table_id", None, None, None, None, None, None),
        ("table_name", None, None, None, None, None, None),
        ("table_type", None, None, None, None, None, None),
    ]

    fake_cursor.fetchall.return_value = [
        (101, "empresas", "BASE"),
        (102, "funcionarios", "BASE"),
    ]

    result = list_tables(fake_connection)

    assert result == [
        {"table_id": 101, "table_name": "empresas", "table_type": "BASE"},
        {"table_id": 102, "table_name": "funcionarios", "table_type": "BASE"},
    ]

    fake_cursor.execute.assert_called_once()
    fake_cursor.close.assert_called_once()


def test_list_columns_returns_metadata():
    fake_connection = MagicMock()
    fake_cursor = fake_connection.cursor.return_value

    fake_cursor.description = [
        ("column_id", None, None, None, None, None, None),
        ("column_name", None, None, None, None, None, None),
        ("data_type", None, None, None, None, None, None),
        ("nulls", None, None, None, None, None, None),
    ]

    fake_cursor.fetchall.return_value = [
        (1, "id", "INTEGER", "N"),
        (2, "nome", "VARCHAR", "Y"),
    ]

    result = list_columns(fake_connection, table_id=101)

    assert result == [
        {
            "column_id": 1,
            "column_name": "id",
            "data_type": "INTEGER",
            "nulls": "N",
        },
        {
            "column_id": 2,
            "column_name": "nome",
            "data_type": "VARCHAR",
            "nulls": "Y",
        },
    ]
    fake_cursor.execute.assert_called_once()

    args, _ = fake_cursor.execute.call_args

    assert "WHERE col.table_id = ?" in args[0]
    assert args[1] == (101,)

    fake_cursor.close.assert_called_once()


def test_list_columns_rejects_invalid_table_id():
    fake_connection = MagicMock()

    with pytest.raises(ValueError):
        list_columns(fake_connection, table_id=-1)

    fake_connection.cursor.assert_not_called()


def test_list_columns_uses_domain_catalog():
    fake_connection = MagicMock()
    fake_cursor = fake_connection.cursor.return_value

    fake_cursor.description = [
        ("column_id", None, None, None, None, None, None),
        ("column_name", None, None, None, None, None, None),
        ("data_type", None, None, None, None, None, None),
        ("nulls", None, None, None, None, None, None),
    ]
    fake_cursor.fetchall.return_value = []

    list_columns(fake_connection, table_id=101)

    sql, parameters = fake_cursor.execute.call_args.args

    assert "SYS.SYSTABCOL" in sql
    assert "SYS.SYSDOMAIN" in sql
    assert "col.domain_id = dom.domain_id" in sql
    assert parameters == (101,)


def test_list_foreign_keys_returns_relationships():
    fake_connection = MagicMock()
    fake_cursor = fake_connection.cursor.return_value

    fake_cursor.description = [
        ("foreign_table_id", None, None, None, None, None, None),
        ("primary_table_id", None, None, None, None, None, None),
        ("foreign_index_id", None, None, None, None, None, None),
        ("primary_index_id", None, None, None, None, None, None),
    ]

    fake_cursor.fetchall.return_value = [
        (102, 101, 1, 1),
    ]

    result = list_foreign_keys(fake_connection, table_id=102)

    assert result == [
        {
            "foreign_table_id": 102,
            "primary_table_id": 101,
            "foreign_index_id": 1,
            "primary_index_id": 1,
        }
    ]

    sql, parameters = fake_cursor.execute.call_args.args

    assert "SYS.SYSFKEY" in sql
    assert "WHERE foreign_table_id = ?" in sql
    assert parameters == (102,)

    fake_cursor.close.assert_called_once()
