"""Executar explicitamente com pytest -s tests/lab_integration.py."""

import os

import pytest

from integracao_bd_dominio.aso import list_occupational_certificates
from integracao_bd_dominio.config import DatabaseConfig
from integracao_bd_dominio.database import open_connection
from integracao_bd_dominio.employees import list_employees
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


def test_local_read_only_lab_queries():
    if os.environ.get("IBD_LAB_RUN") != "yes":
        pytest.skip("Integração de laboratório requer ativação explícita.")

    # A verificação de privilégios é feita pelo operador antes de ativar o teste.
    if os.environ.get("IBD_LAB_READ_ONLY_VERIFIED") != "yes":
        pytest.fail("Conta somente leitura ainda não confirmada.", pytrace=False)

    config = DatabaseConfig.from_env()
    if (
        config.server != "IBD_ATUAL"
        or config.database != "contabil_atual"
        or config.host not in ("127.0.0.1", "localhost")
        or config.user is None
    ):
        pytest.fail("Destino local ou autenticação não confirmados.", pytrace=False)

    try:
        with open_connection(config) as connection:
            raw = {
                "funcionarios": _count(connection, "foempregados"),
                "ferias": _count(connection, "FOFERIAS_AQUISITIVOS"),
                "asos": _count(connection, "FOEMPREGADOS_ATESTADOS_OCUPACIONAIS"),
            }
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
    distinct_companies = len(
        {row["codi_emp"] for rows, _ in results.values() for row in rows}
    )
    for name, (rows, _) in results.items():
        print(f"{name}: {len(rows)}")
    print(f"empresas_distintas: {distinct_companies}")
    for name, count in duplicates.items():
        print(f"identificadores_duplicados_{name}: {count}")

    expected = {"funcionarios": 275, "ferias": 596, "asos": 4}
    failures = []
    for name, (rows, _) in results.items():
        valid = len(rows) == raw[name] and duplicates[name] == 0
        print(f"validacao_{name}: {'OK' if valid else 'FALHA'}")
        if not valid:
            failures.append(name)
        if len(rows) != expected[name]:
            print(f"referencia_{name}: {expected[name]}")
    assert not failures, "Divergência nas contagens brutas ou identidades compostas."
