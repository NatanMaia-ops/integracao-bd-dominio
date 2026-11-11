from typing import Any

from integracao_bd_dominio.queries import execute_query_as_dicts


def list_tables(connection: Any) -> list[dict[str, Any]]:
    sql = """
        SELECT
            table_id,
            table_name,
            table_type_str AS table_type
        FROM SYS.SYSTAB
        ORDER BY table_name
    """

    return execute_query_as_dicts(connection, sql)


def list_columns(
    connection: Any,
    table_id: int,
) -> list[dict[str, Any]]:
    if not isinstance(table_id, (int, bool)) or table_id <= 0:
        raise ValueError("table_id deve ser um inteiro conteudo")

    sql = """
        SELECT
            col.column_id,
            col.column_name,
            dom.domain_name AS data_type,
            col.nulls
        FROM SYS.SYSTABCOL AS col
        JOIN SYS.SYSDOMAIN AS dom
            ON col.domain_id = dom.domain_id
        WHERE col.table_id = ?
        ORDER BY col.column_id
    """

    return execute_query_as_dicts(
        connection,
        sql,
        (table_id,),
    )


def list_foreign_keys(
    connection: Any,
    table_id: int,
) -> list[dict[str, Any]]:
    if not isinstance(table_id, int) or table_id <= 0:
        raise ValueError("table_id deve ser um inteiro positivo.")

    sql = """
        SELECT
            foreign_table_id,
            primary_table_id,
            foreign_index_id,
            primary_index_id
        FROM SYS.SYSFKEY
        WHERE foreign_table_id = ?
        ORDER BY foreign_index_id
    """

    return execute_query_as_dicts(
        connection,
        sql,
        (table_id,),
    )
