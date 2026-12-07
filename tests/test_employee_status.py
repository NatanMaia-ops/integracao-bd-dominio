"""MVP-03B.3: evidências artificiais, sem ODBC ou banco."""

from datetime import date, datetime
from unittest.mock import Mock

import pytest

from integracao_bd_dominio import employees, extractor
from integracao_bd_dominio.employee_status import (
    EmployeeState,
    classify_state,
    snapshot_status,
)


@pytest.mark.parametrize(
    "code,state,projected",
    [
        (1, EmployeeState.WORKING, "ativo"),
        (8, EmployeeState.DEPARTED, "desligado"),
        (9, EmployeeState.VACATION, "desconhecida"),
    ]
    + [(n, EmployeeState.ABSENT, "afastado") for n in (5, 6, 7, 18, 32, 59)],
)
def test_observed_codes(code, state, projected):
    row = {"current_status_count": 1, "current_status_code": code}
    assert classify_state(row) is state
    assert snapshot_status(row) == projected


@pytest.mark.parametrize("count", [None, 0, 2, -1, True, "1"])
@pytest.mark.parametrize("code", [1, 8, 9, 5])
def test_ambiguous_or_missing_state(count, code):
    row = {"current_status_count": count, "current_status_code": code}
    assert classify_state(row) is EmployeeState.UNKNOWN
    assert snapshot_status(row) == "desconhecida"


@pytest.mark.parametrize("code", [None, True, "1", 1.0, 999])
def test_unknown_code(code):
    assert (
        snapshot_status({"current_status_count": 1, "current_status_code": code})
        == "desconhecida"
    )


def test_missing_fields():
    assert snapshot_status({}) == "desconhecida"


def test_query_uses_bound_dates_and_existing_filters(monkeypatch):
    execute = Mock(return_value=[])
    monkeypatch.setattr(employees, "execute_query_as_dicts", execute)
    reference = date(2026, 11, 23)
    connection = object()
    employees.list_employees(
        connection, reference_date=reference, codi_emp=7, i_filiais=2, max_rows=100
    )
    args, kwargs = execute.call_args
    sql = args[1]
    assert args[0] is connection
    assert args[2] == (reference,) * 4 + (7, 2)
    assert kwargs == {"max_rows": 100}
    assert sql.count("af.DATA_REAL <= ?") == 2
    assert sql.count("af.DATA_FIM IS NULL OR af.DATA_FIM >= ?") == 2
    assert (
        sql.count("af.codi_emp = emp.codi_emp AND af.i_empregados = emp.i_empregados")
        == 2
    )
    assert "SELECT COUNT(*)" in sql and "SELECT MIN(af.I_AFASTAMENTOS)" in sql
    assert "JOIN bethadba.FOAFASTAMENTOS" not in sql
    assert "2026-11-23" not in sql


@pytest.mark.parametrize("reference", ["2026-11-23", datetime(2026, 11, 23), True])
def test_bad_reference_before_query(monkeypatch, reference):
    execute = Mock(side_effect=AssertionError("SQL forbidden"))
    monkeypatch.setattr(employees, "execute_query_as_dicts", execute)
    with pytest.raises(ValueError):
        employees.list_employees(object(), reference_date=reference)
    execute.assert_not_called()
    with pytest.raises(ValueError):
        extractor.extract_snapshot(object(), reference_date=reference, approved_companies=(1,))


def test_conflicting_classifier_before_query():
    with pytest.raises(ValueError):
        extractor.extract_snapshot(
            object(),
            reference_date=date(2026, 11, 23),
            approved_companies=(1,),
            classify_employee=lambda row: "ativo",
        )


def test_extractor_uses_provisional_classifier(monkeypatch):
    from test_extractor import simulated

    # Reutiliza exclusivamente a fábrica de dados sintéticos do teste existente.
    connection, _, rows, _, _ = simulated.__wrapped__(monkeypatch)
    rows[0].update(current_status_count=1, current_status_code=5)
    execute = Mock(return_value=rows)
    monkeypatch.setattr(extractor, "list_employees", execute)
    reference = date(2026, 11, 23)
    result = extractor.extract_snapshot(connection, reference_date=reference, approved_companies=(1,))
    assert result["employees"][0]["situacao_funcional"] == "afastado"
    assert execute.call_args.kwargs["reference_date"] == reference
    assert result["version"] == 1
    rows[0]["current_status_count"] = 2
    assert (
        extractor.extract_snapshot(connection, reference_date=reference, approved_companies=(1,))["employees"][
            0
        ]["situacao_funcional"]
        == "desconhecida"
    )
