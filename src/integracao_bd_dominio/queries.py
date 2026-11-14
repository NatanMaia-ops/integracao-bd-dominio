from collections.abc import Sequence
from typing import Any


def execute_query(
    connection: Any,
    sql: str,
    parameters: tuple = (),
) -> list[Any]:
    cursor = connection.cursor()

    try:
        cursor.execute(sql, parameters)

        return cursor.fetchall()

    finally:
        cursor.close()


def rows_to_dicts(
    column_names: Sequence[str], rows: Sequence[Sequence[Any]]
) -> list[dict[str, Any]]:

    if len(column_names) != len(set(column_names)):
        raise ValueError("Existem nomes de colunas duplicados")

    return [dict(zip(column_names, row, strict=True)) for row in rows]


def execute_query_as_dicts(
    connection: Any,
    sql: str,
    parameters: tuple = (),
    *,
    max_rows: int | None = None,
) -> list[dict[str, Any]]:
    cursor = connection.cursor()

    try:
        cursor.execute(sql, parameters)

        if cursor.description is None:
            raise ValueError("A consulta não retornou metadados de colunas")

        column_names = [column[0] for column in cursor.description]

        if max_rows is not None:
            if type(max_rows) is not int or max_rows < 1:
                raise ValueError("Limite de consulta inválido")
            rows = cursor.fetchmany(max_rows + 1)
            if len(rows) > max_rows:
                raise ValueError("Limite de registros da consulta excedido")
        else:
            rows = cursor.fetchall()

        return rows_to_dicts(column_names, rows)

    finally:
        cursor.close()
