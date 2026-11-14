"""Extrai um snapshot completo usando uma conexão fornecida pelo chamador."""

import json
import math
import os
import tempfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from integracao_bd_dominio.aso import list_occupational_certificates
from integracao_bd_dominio.employees import list_employees
from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio.queries import execute_query_as_dicts
from integracao_bd_dominio.report_rules import FUNCTIONAL_STATUSES
from integracao_bd_dominio.snapshots import VERSION, validate_snapshot
from integracao_bd_dominio.vacations import list_vacation_periods


def _date(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        return date.fromisoformat(value).isoformat()
    raise ValueError("Tipo de data inválido")


def _number(value):
    if value is None:
        return None
    if type(value) in (int, float):
        if type(value) is float and not math.isfinite(value):
            raise ValueError("Valor numérico não finito")
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("Valor numérico não finito")
        result = int(value) if value == value.to_integral_value() else float(value)
        if type(result) is float and not math.isfinite(result):
            raise ValueError("Valor numérico não finito")
        return result
    raise ValueError("Tipo numérico inválido")


def _count(connection, table):
    cursor = connection.cursor()
    try:
        cursor.execute(f"SELECT COUNT(*) FROM bethadba.{table}")
        result = cursor.fetchone()
        if result is None or type(result[0]) is not int:
            raise ValueError("Contagem de origem inválida")
        return result[0]
    finally:
        cursor.close()


def _employee_status(row, classify_employee):
    if classify_employee is None:
        return "desconhecida"
    status = classify_employee(row)
    if type(status) is not str or status not in FUNCTIONAL_STATUSES:
        raise ValueError("Classificação funcional inválida")
    return status


def list_companies(connection, *, max_rows=None):
    """Consulta o cadastro completo de empresas, inclusive as sem empregados."""
    return execute_query_as_dicts(
        connection,
        "SELECT codi_emp, nome_emp FROM bethadba.geempre",
        max_rows=max_rows,
    )


def extract_snapshot(connection, *, classify_employee=None):
    """Consulta as quatro entidades e rejeita resultados incompletos ou inválidos."""
    limits = data_limits()
    company_rows = list_companies(connection, max_rows=limits.companies)
    employee_rows = list_employees(connection, max_rows=limits.employees)
    vacation_rows = list_vacation_periods(connection, max_rows=limits.vacations)
    certificate_rows = list_occupational_certificates(
        connection, max_rows=limits.certificates
    )
    sources = (
        "geempre",
        "foempregados",
        "FOFERIAS_AQUISITIVOS",
        "FOEMPREGADOS_ATESTADOS_OCUPACIONAIS",
    )
    rows = (company_rows, employee_rows, vacation_rows, certificate_rows)
    for data, kind in zip(
        rows, ("companies", "employees", "vacations", "certificates"), strict=True
    ):
        if len(data) > getattr(limits, kind):
            raise ValueError(f"Limite de registros excedido: {kind}")
    if any(
        len(data) != _count(connection, table)
        for data, table in zip(rows, sources, strict=True)
    ):
        raise ValueError("Consulta incompleta: contagem diferente da origem")
    snapshot = {
        "snapshot_id": str(uuid4()),
        "version": VERSION,
        "generated_at": datetime.now(UTC).isoformat(),
        "companies": [
            {"codi_emp": row["codi_emp"], "nome_emp": row["nome_emp"]}
            for row in company_rows
        ],
        "employees": [
            {
                "codi_emp": row["codi_emp"],
                "i_empregados": row["i_empregados"],
                "i_filiais": row["i_filiais"],
                "nome": row["funcionario_nome"],
                "situacao_funcional": _employee_status(row, classify_employee),
            }
            for row in employee_rows
        ],
        "vacations": [
            {
                "codi_emp": row["codi_emp"],
                "i_empregados": row["i_empregados"],
                "i_ferias_aquisitivos": row["i_ferias_aquisitivos"],
                "data_inicio": _date(row["data_inicio"]),
                "data_fim": _date(row["data_fim"]),
                "limite_para_gozo": _date(row["limite_para_gozo"]),
                "situacao": row["situacao"],
                "dias_direito": _number(row["dias_direito"]),
                "dias_gozados": _number(row["dias_gozados"]),
                "dias_abono": _number(row["dias_abono"]),
            }
            for row in vacation_rows
        ],
        "certificates": [
            {
                "codi_emp": row["codi_emp"],
                "i_empregados": row["i_empregados"],
                "i_atestado_ocupacional": row["i_atestado_ocupacional"],
                "data": _date(row["data"]),
                "tipo": row["tipo"],
                "data_vencimento": _date(row["data_vencimento"]),
            }
            for row in certificate_rows
        ],
    }
    return validate_snapshot(snapshot)


def write_snapshot(snapshot, output_directory):
    """Publica JSON validado por substituição atômica no diretório configurado."""
    validate_snapshot(snapshot)
    directory = Path(output_directory).expanduser()
    project = Path(__file__).resolve().parents[2]
    if not directory.is_absolute():
        raise ValueError("Diretório absoluto é obrigatório")
    directory = directory.resolve()
    if directory == project or project in directory.parents or not directory.is_dir():
        raise ValueError("Diretório de saída deve existir fora do repositório")
    target = directory / f"{snapshot['snapshot_id']}.snapshot.json"
    if target.exists():
        raise FileExistsError("Snapshot já existe")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=directory,
            prefix=".snapshot-",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            if os.name != "nt":
                temporary.chmod(0o600)
            json.dump(snapshot, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        return target
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
