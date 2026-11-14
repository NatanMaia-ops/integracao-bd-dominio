import sqlite3
from datetime import date
from unittest.mock import MagicMock

import pytest

from integracao_bd_dominio.aso import list_occupational_certificates

COLUMNS = (
    "codi_emp",
    "empresa_nome",
    "i_filiais",
    "i_empregados",
    "funcionario_nome",
    "i_atestado_ocupacional",
    "data",
    "tipo",
    "data_vencimento",
)


def make_connection(rows=()):
    connection = MagicMock()
    cursor = connection.cursor.return_value
    cursor.description = [
        (name, None, None, None, None, None, None) for name in COLUMNS
    ]
    cursor.fetchall.return_value = rows
    return connection, cursor


@pytest.mark.parametrize("expiration", [date(2021, 6, 1), None])
@pytest.mark.parametrize("certificate_type", ["CODIGO_SINTETICO", 7, None])
def test_preserves_registered_dates_and_original_type(expiration, certificate_type):
    values = (
        1,
        "Empresa fictícia",
        2,
        10,
        "Pessoa A",
        3,
        date(2020, 1, 1),
        certificate_type,
        expiration,
    )
    connection, cursor = make_connection([values])

    assert list_occupational_certificates(connection) == [
        dict(zip(COLUMNS, values, strict=True))
    ]
    cursor.close.assert_called_once()
    connection.close.assert_not_called()


@pytest.mark.parametrize(
    "filters,conditions,parameters",
    [
        ({}, [], ()),
        ({"codi_emp": 1}, ["emp.codi_emp = ?"], (1,)),
        ({"i_filiais": 2}, ["emp.i_filiais = ?"], (2,)),
        (
            {"codi_emp": 1, "i_filiais": 2},
            ["emp.codi_emp = ?", "emp.i_filiais = ?"],
            (1, 2),
        ),
    ],
)
def test_filters_are_parameterized_without_excluding_history_or_null_expiration(
    filters, conditions, parameters
):
    connection, cursor = make_connection()

    list_occupational_certificates(connection, **filters)

    cursor.execute.assert_called_once()
    sql, actual_parameters = cursor.execute.call_args.args
    sql = " ".join(sql.split())
    assert actual_parameters == parameters
    assert sql.count("?") == len(parameters)
    if conditions:
        assert sql.split(" WHERE ")[1].split(" ORDER BY ")[0] == " AND ".join(
            conditions
        )
    else:
        assert " WHERE " not in sql


def test_sql_uses_unique_aliases_and_complete_relationship_keys_without_exams():
    connection, cursor = make_connection()

    list_occupational_certificates(connection)

    sql, _ = cursor.execute.call_args.args
    sql = " ".join(sql.split())
    assert "FROM bethadba.FOEMPREGADOS_ATESTADOS_OCUPACIONAIS AS aso" in sql
    assert (
        "JOIN bethadba.foempregados AS emp ON aso.CODI_EMP = emp.codi_emp "
        "AND aso.I_EMPREGADOS = emp.i_empregados"
    ) in sql
    assert (
        "JOIN bethadba.fofiliais AS filial ON emp.codi_emp = filial.codi_emp "
        "AND emp.i_filiais = filial.i_filiais"
    ) in sql
    assert (
        "JOIN bethadba.geempre AS empresa ON filial.codi_emp = empresa.codi_emp" in sql
    )
    assert sql.count("JOIN ") == 3
    assert "FOEMPREGADOS_ATESTADOS_OCUPACIONAIS_EXAMES" not in sql.upper()
    assert "*" not in sql
    assert "DISTINCT" not in sql.upper()
    selected = sql.split(" FROM ")[0][7:].split(",")
    assert [field.strip().split(" AS ")[-1] for field in selected] == list(COLUMNS)
    assert len(COLUMNS) == len(set(COLUMNS))
    assert "aso.DATA_VENCIMENTO AS data_vencimento" in sql


def test_preserves_null_fields():
    values = (1, None, 2, 10, None, 3, None, None, None)
    connection, _ = make_connection([values])

    assert list_occupational_certificates(connection) == [
        dict(zip(COLUMNS, values, strict=True))
    ]


def test_returns_empty_result():
    connection, cursor = make_connection()

    assert list_occupational_certificates(connection) == []
    cursor.close.assert_called_once()


@pytest.mark.parametrize(
    "failure_stage", ["execute", "fetchall", "conversion", "metadata"]
)
def test_closes_cursor_and_preserves_connection_on_failure(failure_stage):
    connection, cursor = make_connection()
    if failure_stage == "conversion":
        cursor.fetchall.return_value = [(1,)]
        error = ValueError
    elif failure_stage == "metadata":
        cursor.description = None
        error = ValueError
    else:
        getattr(cursor, failure_stage).side_effect = RuntimeError("Falha simulada")
        error = RuntimeError

    with pytest.raises(error):
        list_occupational_certificates(connection)

    cursor.close.assert_called_once()
    connection.close.assert_not_called()


@pytest.mark.parametrize(
    "filters,expected_keys",
    [
        ({}, [(1, 10, 1), (1, 10, 2), (1, 20, 1), (2, 10, 1)]),
        ({"codi_emp": 2}, [(2, 10, 1)]),
        ({"i_filiais": 2}, [(1, 20, 1)]),
        ({"i_filiais": 1}, [(1, 10, 1), (1, 10, 2), (2, 10, 1)]),
        ({"codi_emp": 1, "i_filiais": 1}, [(1, 10, 1), (1, 10, 2)]),
        ({"codi_emp": 1, "i_filiais": 3}, []),
    ],
)
def test_joins_preserve_multiple_certificates_and_composite_identity(
    filters, expected_keys
):
    # CTEs sintéticas em memória: somente leitura, sem conexão ao Domínio.
    fixtures = """
        WITH geempre(codi_emp, nome_emp) AS (
            VALUES (1, 'Empresa A'), (2, 'Empresa B')
        ), fofiliais(codi_emp, i_filiais) AS (
            VALUES (1, 1), (1, 2), (1, 3), (2, 1)
        ), foempregados(codi_emp, i_empregados, i_filiais, nome) AS (
            VALUES (1, 10, 1, 'Pessoa A'), (2, 10, 1, 'Pessoa B'),
                   (1, 20, 2, 'Pessoa C'), (1, 30, 3, 'Pessoa sem ASO')
        ), FOEMPREGADOS_ATESTADOS_OCUPACIONAIS(
            CODI_EMP, I_EMPREGADOS, I_ATESTADO_OCUPACIONAL,
            DATA, TIPO, DATA_VENCIMENTO
        ) AS (
            VALUES (1, 10, 1, '2000-01-01', 'X', '2001-01-01'),
                   (1, 10, 2, '2020-01-01', 'Y', NULL),
                   (2, 10, 1, '2020-01-01', 'Z', NULL),
                   (1, 20, 1, '2020-01-01', 'W', '2022-01-01')
        )
    """
    connection, cursor = make_connection()
    local = sqlite3.connect(":memory:")
    local.execute("PRAGMA query_only = ON")

    def execute_synthetic_query(sql, parameters):
        result = local.execute(fixtures + sql.replace("bethadba.", ""), parameters)
        try:
            cursor.description = result.description
            cursor.fetchall.return_value = result.fetchall()
        finally:
            result.close()

    cursor.execute.side_effect = execute_synthetic_query
    try:
        result = list_occupational_certificates(connection, **filters)
    finally:
        local.close()

    keys = [
        (row["codi_emp"], row["i_empregados"], row["i_atestado_ocupacional"])
        for row in result
    ]
    assert keys == expected_keys
    assert len(keys) == len(set(keys))
    for row in result:
        assert row["empresa_nome"] == {1: "Empresa A", 2: "Empresa B"}[row["codi_emp"]]
        assert (
            row["funcionario_nome"]
            == {
                (1, 10): "Pessoa A",
                (2, 10): "Pessoa B",
                (1, 20): "Pessoa C",
            }[(row["codi_emp"], row["i_empregados"])]
        )
    cursor.close.assert_called_once()
