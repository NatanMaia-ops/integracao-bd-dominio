"""Guarda do laboratório verificada sem abrir conexão ODBC."""

import importlib.util
from pathlib import Path, PureWindowsPath
from unittest.mock import MagicMock

import pytest

from integracao_bd_dominio.config import DatabaseConfig

module_path = Path(__file__).with_name("lab_integration.py")
spec = importlib.util.spec_from_file_location("lab_integration", module_path)
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)


def lab_config(**changes):
    values = {
        "server": "IBD_M32_LAB",
        "database": "contabil_atual",
        "driver": "SQL Anywhere 17",
        "user": "synthetic-user",
        "password": "synthetic-password",
        "host": None,
    }
    values.update(changes)
    return DatabaseConfig(**values)


def test_exact_local_shared_memory_destination():
    assert lab.local_lab_destination_allowed(lab_config(), authorized=True)


@pytest.mark.parametrize(
    "changes",
    [
        {"server": "OTHER"},
        {"database": "other"},
        {"driver": "Other Driver"},
        {"host": "127.0.0.1"},
        {"host": "localhost"},
        {"host": "remote.example"},
        {"user": None, "password": None},
    ],
)
def test_unapproved_or_ambiguous_destination(changes):
    assert not lab.local_lab_destination_allowed(lab_config(**changes), authorized=True)


def test_authorization_is_required():
    assert not lab.local_lab_destination_allowed(lab_config(), authorized=False)


def test_lab_test_does_not_connect_without_run_flag(monkeypatch):
    monkeypatch.delenv("IBD_LAB_RUN", raising=False)
    with pytest.raises(pytest.skip.Exception):
        lab.test_authorized_local_lab_queries()


def test_lab_test_does_not_connect_without_authorization(monkeypatch):
    monkeypatch.setenv("IBD_LAB_RUN", "yes")
    monkeypatch.delenv("IBD_LAB_AUTHORIZED", raising=False)
    monkeypatch.setenv("IBD_DB_SERVER", "IBD_M32_LAB")
    monkeypatch.setenv("IBD_DB_NAME", "contabil_atual")
    monkeypatch.setenv("IBD_DB_DRIVER", "SQL Anywhere 17")
    monkeypatch.setenv("IBD_DB_USER", "synthetic-user")
    monkeypatch.setenv("IBD_DB_PASSWORD", "synthetic-password")
    monkeypatch.delenv("IBD_DB_HOST", raising=False)
    with pytest.raises(pytest.fail.Exception):
        lab.test_authorized_local_lab_queries()


@pytest.fixture
def authorized_probe(monkeypatch):
    fixture_file = PureWindowsPath(r"C:\lab-sintetico\fixture.db")
    monkeypatch.setattr(lab, "EXPECTED_FILE", fixture_file)
    monkeypatch.setenv("IBD_LAB_RUN", "yes")
    monkeypatch.setenv("IBD_LAB_AUTHORIZED", "yes")
    monkeypatch.setenv("IBD_LAB_EXPECTED_DB_FILE", str(fixture_file))
    monkeypatch.delenv("SQLCONNECT", raising=False)
    monkeypatch.setattr(lab.DatabaseConfig, "from_env", lab_config)
    native = MagicMock()
    monkeypatch.setattr("pyodbc.connect", native)
    return native, fixture_file


@pytest.mark.parametrize("configured", [None, r"C:fixture.db", r"C:\outro\fixture.db"])
def test_lab_requires_explicit_reviewed_file_before_connect(
    authorized_probe, monkeypatch, configured
):
    native, _ = authorized_probe
    if configured is None:
        monkeypatch.delenv("IBD_LAB_EXPECTED_DB_FILE")
    else:
        monkeypatch.setenv("IBD_LAB_EXPECTED_DB_FILE", configured)
    with pytest.raises(pytest.fail.Exception, match="Arquivo físico autorizado"):
        lab.test_authorized_local_lab_queries()
    native.assert_not_called()


def test_lab_rejects_sqlconnect_before_connect(authorized_probe, monkeypatch):
    native, _ = authorized_probe
    monkeypatch.setenv("SQLCONNECT", "UID=fixture-sqlconnect")
    with pytest.raises(pytest.fail.Exception, match="Falha na conexão"):
        lab.test_authorized_local_lab_queries()
    native.assert_not_called()


@pytest.mark.parametrize(
    "field,unexpected",
    [
        (0, "OUTRO_SERVIDOR"),
        (1, "outro_banco"),
        (2, r"C:\outra-raiz\fixture.db"),
        (2, r"C:fixture.db"),
        (2, None),
    ],
)
def test_identity_mismatch_stops_before_any_data_query(
    authorized_probe, field, unexpected
):
    native, fixture_file = authorized_probe
    connection = native.return_value
    cursor = connection.cursor.return_value
    row = [lab.LAB_SERVER, lab.LAB_DATABASE, str(fixture_file)]
    row[field] = unexpected
    cursor.fetchone.return_value = row
    with pytest.raises(pytest.fail.Exception, match="Falha na conexão"):
        lab.test_authorized_local_lab_queries()
    connection.cursor.assert_called_once()
    cursor.execute.assert_called_once_with(lab.IDENTITY_SQL)
    cursor.close.assert_called_once()
    connection.close.assert_called_once()


def test_expected_identity_allows_aggregate_validation(authorized_probe, monkeypatch):
    native, fixture_file = authorized_probe
    cursor = native.return_value.cursor.return_value
    cursor.fetchone.side_effect = [
        (lab.LAB_SERVER, lab.LAB_DATABASE, str(fixture_file)),
        (0,),
        (0,),
        (0,),
        (0,),
    ]
    for name in (
        "list_companies",
        "list_employees",
        "list_vacation_periods",
        "list_occupational_certificates",
    ):
        monkeypatch.setattr(lab, name, MagicMock(return_value=[]))
    lab.test_authorized_local_lab_queries()
    assert cursor.execute.call_args_list[0].args == (lab.IDENTITY_SQL,)
    assert cursor.execute.call_count == 5
    native.return_value.close.assert_called_once()


def company_rows(*ids):
    return [
        {"codi_emp": identifier, "nome_emp": "Empresa sintética"} for identifier in ids
    ]


def related_rows(*ids):
    return {"funcionarios": ([{"codi_emp": identifier} for identifier in ids], ())}


def test_company_without_employees_is_valid():
    valid, registered, represented, duplicates, unknown = lab._company_validation(
        company_rows(1, 2), 2, related_rows(1)
    )
    assert (valid, registered, represented, duplicates, unknown) == (True, 2, 1, 0, 0)


def test_company_with_employees_is_valid():
    valid, registered, represented, duplicates, unknown = lab._company_validation(
        company_rows(1), 1, related_rows(1)
    )
    assert (valid, registered, represented, duplicates, unknown) == (True, 1, 1, 0, 0)


def test_companies_without_vacations_or_asos_are_valid():
    results = {
        "funcionarios": ([{"codi_emp": 1}], ()),
        "ferias": ([], ()),
        "asos": ([], ()),
    }
    assert lab._company_validation(company_rows(1, 2), 2, results)[0]


def test_nonexistent_company_reference_is_rejected():
    valid, _, _, _, unknown = lab._company_validation(
        company_rows(1), 1, related_rows(2)
    )
    assert not valid
    assert unknown == 1


def test_duplicate_company_identifier_is_rejected():
    valid, _, _, duplicates, _ = lab._company_validation(
        company_rows(1, 1), 2, related_rows(1)
    )
    assert not valid
    assert duplicates == 1


def test_lost_company_is_rejected_even_when_unrepresented():
    valid, registered, represented, _, _ = lab._company_validation(
        company_rows(1), 2, related_rows(1)
    )
    assert not valid
    assert (registered, represented) == (1, 1)
