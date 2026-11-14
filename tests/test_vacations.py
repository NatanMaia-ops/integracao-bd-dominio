import sqlite3
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from integracao_bd_dominio.vacations import list_vacation_periods

COLUMNS = (
    "codi_emp",
    "empresa_nome",
    "i_filiais",
    "i_empregados",
    "funcionario_nome",
    "i_ferias_aquisitivos",
    "data_inicio",
    "data_fim",
    "limite_para_gozo",
    "dias_direito",
    "dias_gozados",
    "dias_abono",
    "situacao",
)


def make_connection(rows=()):
    connection = MagicMock()
    cursor = connection.cursor.return_value
    cursor.description = [
        (name, None, None, None, None, None, None) for name in COLUMNS
    ]
    cursor.fetchall.return_value = rows
    return connection, cursor


def test_returns_original_dates_days_and_uninterpreted_situation():
    values = (
        1,
        "Empresa fictícia",
        2,
        10,
        "Pessoa A",
        3,
        date(2020, 1, 1),
        date(2020, 12, 31),
        date(2021, 12, 31),
        Decimal(30),
        Decimal("12.5"),
        Decimal(0),
        "CODIGO_SINTETICO",
    )
    connection, cursor = make_connection([values])

    assert list_vacation_periods(connection) == [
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
def test_filters_use_odbc_parameters_without_historical_exclusions(
    filters, conditions, parameters
):
    connection, cursor = make_connection()

    list_vacation_periods(connection, **filters)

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


def test_sql_selects_unique_aliases_and_only_confirmed_relationships():
    connection, cursor = make_connection()

    list_vacation_periods(connection)

    sql, _ = cursor.execute.call_args.args
    sql = " ".join(sql.split())
    assert "FROM bethadba.FOFERIAS_AQUISITIVOS AS periodo" in sql
    assert (
        "JOIN bethadba.foempregados AS emp ON periodo.CODI_EMP = emp.codi_emp "
        "AND periodo.I_EMPREGADOS = emp.i_empregados"
    ) in sql
    assert (
        "JOIN bethadba.fofiliais AS filial ON emp.codi_emp = filial.codi_emp "
        "AND emp.i_filiais = filial.i_filiais"
    ) in sql
    assert (
        "JOIN bethadba.geempre AS empresa ON filial.codi_emp = empresa.codi_emp" in sql
    )
    assert sql.count("JOIN ") == 3
    assert "FOFERIAS_GOZO" not in sql.upper()
    assert "FOFERIAS_PROGRAMACAO" not in sql.upper()
    assert "*" not in sql
    assert "DISTINCT" not in sql.upper()
    selected = sql.split(" FROM ")[0][7:].split(",")
    assert [field.strip().split(" AS ")[-1] for field in selected] == list(COLUMNS)
    assert len(COLUMNS) == len(set(COLUMNS))


def test_preserves_null_dates_and_values():
    values = (1, None, 2, 10, None, 3, None, None, None, None, None, None, None)
    connection, _ = make_connection([values])

    assert list_vacation_periods(connection) == [
        dict(zip(COLUMNS, values, strict=True))
    ]


def test_returns_empty_result():
    connection, cursor = make_connection()

    assert list_vacation_periods(connection) == []
    cursor.close.assert_called_once()


@pytest.mark.parametrize("failure_stage", ["execute", "fetchall", "conversion"])
def test_closes_cursor_and_preserves_connection_on_failure(failure_stage):
    connection, cursor = make_connection()
    if failure_stage == "conversion":
        cursor.fetchall.return_value = [(1,)]
        error = ValueError
    else:
        getattr(cursor, failure_stage).side_effect = RuntimeError("Falha simulada")
        error = RuntimeError

    with pytest.raises(error):
        list_vacation_periods(connection)

    cursor.close.assert_called_once()
    connection.close.assert_not_called()


@pytest.mark.parametrize(
    "filters,expected_keys",
    [
        ({}, [(1, 10, 1), (1, 10, 2), (2, 10, 1)]),
        ({"codi_emp": 2}, [(2, 10, 1)]),
        ({"i_filiais": 1}, [(1, 10, 1), (1, 10, 2), (2, 10, 1)]),
        ({"codi_emp": 1, "i_filiais": 2}, []),
    ],
)
def test_joins_preserve_composite_period_identity_without_multiplying_rows(
    filters, expected_keys
):
    # Executa os JOINs sobre CTEs sintéticas, somente SELECT, sem banco do Domínio.
    fixtures = """
        WITH geempre(codi_emp, nome_emp) AS (
            VALUES (1, 'Empresa A'), (2, 'Empresa B')
        ), fofiliais(codi_emp, i_filiais) AS (
            VALUES (1, 1), (1, 2), (2, 1)
        ), foempregados(codi_emp, i_empregados, i_filiais, nome) AS (
            VALUES (1, 10, 1, 'Pessoa A'), (2, 10, 1, 'Pessoa B')
        ), FOFERIAS_AQUISITIVOS(
            CODI_EMP, I_EMPREGADOS, I_FERIAS_AQUISITIVOS, DATA_INICIO,
            DATA_FIM, LIMITE_PARA_GOZO, DIAS_DIREITO, DIAS_GOZADOS,
            DIAS_ABONO, SITUACAO
        ) AS (
            VALUES (1, 10, 1, '2000-01-01', NULL, NULL, 30, 30, 0, 'X'),
                   (1, 10, 2, '2020-01-01', NULL, NULL, 30, 0, 0, 'Y'),
                   (2, 10, 1, '2020-01-01', NULL, NULL, 30, 0, 0, 'Z')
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
        result = list_vacation_periods(connection, **filters)
    finally:
        local.close()

    keys = [
        (row["codi_emp"], row["i_empregados"], row["i_ferias_aquisitivos"])
        for row in result
    ]
    assert keys == expected_keys
    assert len(keys) == len(set(keys))
    for row in result:
        company = row["codi_emp"]
        assert row["empresa_nome"] == {1: "Empresa A", 2: "Empresa B"}[company]
        assert row["funcionario_nome"] == {1: "Pessoa A", 2: "Pessoa B"}[company]
    cursor.close.assert_called_once()
