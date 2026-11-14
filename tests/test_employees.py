from datetime import date
from unittest.mock import MagicMock

import pytest

from integracao_bd_dominio.employees import list_employees

COLUMNS = (
    "codi_emp",
    "empresa_nome",
    "i_filiais",
    "filial_nome",
    "i_empregados",
    "funcionario_nome",
    "matricula",
    "admissao",
)


def make_connection(rows=()):
    connection = MagicMock()
    cursor = connection.cursor.return_value
    cursor.description = [
        (name, None, None, None, None, None, None) for name in COLUMNS
    ]
    cursor.fetchall.return_value = rows
    return connection, cursor


def test_list_employees_returns_company_branch_and_employee():
    connection, cursor = make_connection(
        [
            (
                1,
                "Empresa fictícia",
                2,
                "Filial fictícia",
                10,
                "Pessoa A",
                "0010",
                date(2020, 1, 2),
            )
        ]
    )

    assert list_employees(connection) == [
        {
            "codi_emp": 1,
            "empresa_nome": "Empresa fictícia",
            "i_filiais": 2,
            "filial_nome": "Filial fictícia",
            "i_empregados": 10,
            "funcionario_nome": "Pessoa A",
            "matricula": "0010",
            "admissao": date(2020, 1, 2),
        }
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
def test_list_employees_parameterizes_optional_filters(filters, conditions, parameters):
    connection, cursor = make_connection()

    list_employees(connection, **filters)

    cursor.execute.assert_called_once()
    sql, actual_parameters = cursor.execute.call_args.args
    normalized_sql = " ".join(sql.split())
    assert actual_parameters == parameters
    if conditions:
        assert " WHERE " + " AND ".join(conditions) + " ORDER BY " in normalized_sql
    else:
        assert " WHERE " not in normalized_sql
    assert sql.count("?") == len(parameters)


def test_list_employees_joins_on_complete_keys_without_history():
    connection, cursor = make_connection()

    list_employees(connection)

    sql, _ = cursor.execute.call_args.args
    sql = " ".join(sql.split())
    assert "FROM bethadba.foempregados AS emp" in sql
    assert (
        "JOIN bethadba.fofiliais AS filial ON emp.codi_emp = filial.codi_emp "
        "AND emp.i_filiais = filial.i_filiais"
    ) in sql
    assert (
        "JOIN bethadba.geempre AS empresa ON filial.codi_emp = empresa.codi_emp"
    ) in sql
    assert sql.count("JOIN ") == 2
    assert "forescisoes" not in sql.lower()
    assert "DISTINCT" not in sql.upper()
    assert "*" not in sql
    select_clause = sql.split(" FROM ")[0]
    aliases = [
        field.strip().split(" AS ")[-1] for field in select_clause[7:].split(",")
    ]
    assert aliases == list(COLUMNS)
    assert len(aliases) == len(set(aliases))


def test_list_employees_preserves_composite_identity_and_row_count():
    # Mesmo identificador e filial em empresas diferentes representam dois vínculos.
    rows = [
        (1, "Empresa A", 1, "Filial A", 10, "Pessoa A", "10", None),
        (2, "Empresa B", 1, "Filial B", 10, "Pessoa B", "10", None),
    ]
    connection, _ = make_connection(rows)

    result = list_employees(connection)

    assert len(result) == 2
    assert [(row["codi_emp"], row["i_empregados"]) for row in result] == [
        (1, 10),
        (2, 10),
    ]
    assert [(row["empresa_nome"], row["filial_nome"]) for row in result] == [
        ("Empresa A", "Filial A"),
        ("Empresa B", "Filial B"),
    ]


def test_list_employees_returns_empty_result():
    connection, cursor = make_connection()

    assert list_employees(connection) == []
    cursor.close.assert_called_once()


def test_list_employees_preserves_optional_null_values():
    connection, _ = make_connection([(1, None, 2, None, 10, "Pessoa A", None, None)])

    result = list_employees(connection)

    assert result[0]["empresa_nome"] is None
    assert result[0]["filial_nome"] is None
    assert result[0]["matricula"] is None
    assert result[0]["admissao"] is None


@pytest.mark.parametrize("failure_stage", ["execute", "fetchall", "conversion"])
def test_list_employees_closes_cursor_on_failure(failure_stage):
    connection, cursor = make_connection()
    if failure_stage == "conversion":
        cursor.fetchall.return_value = [(1,)]
        expected_error = ValueError
    else:
        getattr(cursor, failure_stage).side_effect = RuntimeError("Falha simulada")
        expected_error = RuntimeError

    with pytest.raises(expected_error):
        list_employees(connection)

    cursor.close.assert_called_once()
    connection.close.assert_not_called()
