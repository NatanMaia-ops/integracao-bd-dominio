"""Executar explicitamente com pytest -s tests/lab_integration.py."""

import os

import pytest

from integracao_bd_dominio.aso import list_occupational_certificates
from integracao_bd_dominio.config import DatabaseConfig
from integracao_bd_dominio.database import open_connection
from integracao_bd_dominio.employees import list_employees
from integracao_bd_dominio.extractor import list_companies
from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio.vacations import list_vacation_periods


def _count(connection, table):
    # Nomes fixos definidos somente neste módulo; nunca recebem entrada externa.
    cursor = connection.cursor()
    try:
        cursor.execute(f"SELECT COUNT(*) FROM bethadba.{table}")
        return cursor.fetchone()[0]
    finally:
        cursor.close()


def _unique_count(rows, fields):
    keys = [tuple(row[field] for field in fields) for row in rows]
    return len(keys) - len(set(keys))


def _company_validation(company_rows, raw_count, results):
    company_ids = [row["codi_emp"] for row in company_rows]
    registered = set(company_ids)
    represented = {row["codi_emp"] for rows, _ in results.values() for row in rows}
    duplicates = len(company_ids) - len(registered)
    unknown_references = len(represented - registered)
    valid = (
        len(company_rows) == raw_count and duplicates == 0 and unknown_references == 0
    )
    return valid, len(registered), len(represented), duplicates, unknown_references


def local_lab_destination_allowed(config, *, authorized):
    """Aceita apenas o laboratório local identificado e autorizado."""
    return (
        authorized
        and config.server == "IBD_M32_LAB"
        and config.database == "contabil_atual"
        and config.driver == "SQL Anywhere 17"
        and config.host is None  # Sem Host, SQL Anywhere usa SharedMemory local.
        and config.user is not None
        and config.password is not None
    )


def test_authorized_local_lab_queries():
    if os.environ.get("IBD_LAB_RUN") != "yes":
        pytest.skip("Integração de laboratório requer ativação explícita.")

    config = DatabaseConfig.from_env()
    if not local_lab_destination_allowed(
        config, authorized=os.environ.get("IBD_LAB_AUTHORIZED") == "yes"
    ):
        pytest.fail("Destino local ou autenticação não confirmados.", pytrace=False)

    try:
        with open_connection(config) as connection:
            raw = {
                "empresas": _count(connection, "geempre"),
                "funcionarios": _count(connection, "foempregados"),
                "ferias": _count(connection, "FOFERIAS_AQUISITIVOS"),
                "asos": _count(connection, "FOEMPREGADOS_ATESTADOS_OCUPACIONAIS"),
            }
            companies = list_companies(connection, max_rows=data_limits().companies)
            employees = list_employees(connection)
            vacations = list_vacation_periods(connection)
            certificates = list_occupational_certificates(connection)
    except Exception:  # noqa: BLE001 - qualquer erro ODBC pode conter credenciais
        # Erros ODBC podem conter a string de conexão; nunca exibi-los aqui.
        pytest.fail("Falha na conexão ou nas consultas do laboratório.", pytrace=False)

    results = {
        "funcionarios": (employees, ("codi_emp", "i_empregados")),
        "ferias": (vacations, ("codi_emp", "i_empregados", "i_ferias_aquisitivos")),
        "asos": (certificates, ("codi_emp", "i_empregados", "i_atestado_ocupacional")),
    }
    duplicates = {
        name: _unique_count(rows, fields) for name, (rows, fields) in results.items()
    }
    (
        companies_valid,
        registered_companies,
        represented_companies,
        company_duplicates,
        unknown_company_references,
    ) = _company_validation(companies, raw["empresas"], results)
    for name, (rows, _) in results.items():
        print(f"{name}: {len(rows)}")
    print(f"empresas_cadastradas_extraidas: {registered_companies}")
    print(f"empresas_representadas_nos_registros: {represented_companies}")
    print(f"identificadores_duplicados_empresas: {company_duplicates}")
    print(f"referencias_empresariais_inexistentes: {unknown_company_references}")
    for name, count in duplicates.items():
        print(f"identificadores_duplicados_{name}: {count}")

    expected = {"empresas": 131, "funcionarios": 275, "ferias": 596, "asos": 4}
    failures = []
    print(f"validacao_empresas: {'OK' if companies_valid else 'FALHA'}")
    if not companies_valid:
        failures.append("empresas")
    if len(companies) != expected["empresas"]:
        print(f"referencia_empresas: {expected['empresas']}")
    for name, (rows, _) in results.items():
        valid = len(rows) == raw[name] and duplicates[name] == 0
        print(f"validacao_{name}: {'OK' if valid else 'FALHA'}")
        if not valid:
            failures.append(name)
        if len(rows) != expected[name]:
            print(f"referencia_{name}: {expected[name]}")
    assert not failures, "Divergência nas contagens brutas ou identidades compostas."
