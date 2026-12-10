"""Extrai um snapshot completo usando uma conexão fornecida pelo chamador."""

import json
import math
import os
import tempfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from integracao_bd_dominio.aso import list_occupational_certificates, list_occupational_certificates_v3
from integracao_bd_dominio.company_identity import normalize_cnpj
from integracao_bd_dominio.config import executable_extraction_scope, extraction_scope_from_env, validate_extraction_companies
from integracao_bd_dominio.employee_status import snapshot_status
from integracao_bd_dominio.employees import list_employees
from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio.queries import execute_query_as_dicts
from integracao_bd_dominio.report_rules import FUNCTIONAL_STATUSES
from integracao_bd_dominio.snapshots import VERSION, ASO_SOURCES_V3, validate_snapshot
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


def _count(connection, table, company):
    if table not in {"geempre", "foempregados", "FOFERIAS_AQUISITIVOS", "FOEMPREGADOS_ATESTADOS_OCUPACIONAIS", "FOMONITORAMENTO_SAUDE_TRABALHADOR"}:
        raise ValueError("Tabela de contagem inválida")
    cursor = connection.cursor()
    try:
        cursor.execute(f"SELECT COUNT(*) FROM bethadba.{table} WHERE codi_emp = ?", (company,))
        result = cursor.fetchone()
        if result is None or type(result[0]) is not int:
            raise ValueError("Contagem de origem inválida")
        return result[0]
    finally:
        cursor.close()


def _employee_status(row, classify_employee, version):
    if classify_employee is None:
        return "desconhecida"
    status = classify_employee(row)
    allowed = FUNCTIONAL_STATUSES | {"ferias"} if version in (2, 3) else FUNCTIONAL_STATUSES
    if type(status) is not str or status not in allowed:
        raise ValueError("Classificação funcional inválida")
    return status


def list_companies(connection, *, codi_emp, max_rows=None, include_inscription=False):
    """Consulta uma empresa explicitamente selecionada.

    `include_inscription` (somente snapshot v3) lê também `cgce_emp`; o valor bruto nunca sai do
    extrator: só um CNPJ válido é publicado, como `cnpj`.
    """
    validate_extraction_companies((codi_emp,))
    return execute_query_as_dicts(
        connection,
        "SELECT codi_emp, nome_emp, cgce_emp FROM bethadba.geempre WHERE codi_emp = ?"
        if include_inscription is True
        else "SELECT codi_emp, nome_emp FROM bethadba.geempre WHERE codi_emp = ?",
        (codi_emp,),
        max_rows=max_rows,
    )


def _snapshot_company(row, version):
    company = {"codi_emp": row["codi_emp"], "nome_emp": row["nome_emp"]}
    if version == 3:
        cnpj = normalize_cnpj(row.get("cgce_emp"))
        if cnpj is not None:
            company["cnpj"] = cnpj
    return company


def _discover_companies(connection, *, batch_size=128):
    """Lê catálogo completo na transação do chamador; não abre nem encerra conexão.

    O chamador deve garantir uma visão transacional consistente para contagem
    e leitura. Esta função não autoriza o modo all nem publica snapshots.
    """
    if type(batch_size) is not int or not 1 <= batch_size <= 1000:
        raise ValueError("Tamanho do lote de empresas inválido")
    limits = data_limits()
    cursor = connection.cursor()
    try:
        cursor.execute("SELECT COUNT(*) FROM bethadba.geempre")
        count_row = cursor.fetchone()
        if count_row is None or len(count_row) != 1 or type(count_row[0]) is not int or count_row[0] < 0:
            raise ValueError("Contagem do catálogo de empresas inválida")
        expected = count_row[0]
        if expected == 0:
            raise ValueError("Catálogo de empresas vazio")
        if expected > limits.companies:
            raise ValueError("Limite de empresas excedido")
        cursor.execute("SELECT codi_emp, nome_emp FROM bethadba.geempre ORDER BY codi_emp")
        if cursor.description is None or len(cursor.description) != 2 or [
            str(column[0]).lower() for column in cursor.description
        ] != ["codi_emp", "nome_emp"]:
            raise ValueError("Metadados do catálogo de empresas inválidos")
        result = []
        last_id = None
        while True:
            size = min(batch_size, expected - len(result) + 1)
            batch = cursor.fetchmany(size)
            if batch is None or len(batch) > size:
                raise ValueError("Leitura do catálogo de empresas inválida")
            if not batch:
                break
            for row in batch:
                if len(row) != 2:
                    raise ValueError("Linha do catálogo de empresas inválida")
                company_id, name = row
                if (type(company_id) is not int or company_id < 0
                        or type(name) is not str or len(name) > limits.text_chars):
                    raise ValueError("Empresa do catálogo incompatível com o contrato")
                if last_id is not None and company_id <= last_id:
                    raise ValueError("Empresas duplicadas ou fora de ordem")
                last_id = company_id
                result.append({"codi_emp": company_id, "nome_emp": name})
                if len(result) > expected:
                    raise ValueError("Contagem divergente do catálogo de empresas")
        if len(result) != expected:
            raise ValueError("Catálogo de empresas incompleto")
        return result
    finally:
        cursor.close()


def extract_snapshot(
    connection, *, classify_employee=None, after_companies=None, reference_date=None,
    snapshot_version=None, approved_companies=None, fonte_aso=None,
    isolate_company_failures=False, return_failures=False,
):
    """Consulta as quatro entidades e rejeita resultados incompletos ou inválidos.

    Com isolate_company_failures=True, falhas em uma empresa autorizada não
    interrompem a extração das demais; falha apenas se nenhuma empresa tiver êxito.
    """
    scope = executable_extraction_scope(approved_companies)
    if not isolate_company_failures:
        snapshot = _extract_snapshot_for_scope(
            connection, scope, classify_employee=classify_employee,
            after_companies=after_companies, reference_date=reference_date,
            snapshot_version=snapshot_version, fonte_aso=fonte_aso,
        )
        return (snapshot, {}) if return_failures else snapshot
    return _extract_isolated_multi_company(
        connection, scope, classify_employee=classify_employee,
        after_companies=after_companies, reference_date=reference_date,
        snapshot_version=snapshot_version, fonte_aso=fonte_aso,
        return_failures=return_failures,
    )


def _extract_isolated_multi_company(
    connection, scope, *, classify_employee=None, after_companies=None,
    reference_date=None, snapshot_version=None, fonte_aso=None, return_failures=False,
):
    version = VERSION if snapshot_version is None else snapshot_version
    limits = data_limits()
    companies, employees, vacations, certificates = [], [], [], []
    failures = {}
    for company in scope:
        try:
            part = _extract_snapshot_for_scope(
                connection, (company,), classify_employee=classify_employee,
                after_companies=after_companies, reference_date=reference_date,
                snapshot_version=snapshot_version, fonte_aso=fonte_aso,
            )
        except Exception as error:
            failures[company] = type(error).__name__
            continue
        companies.extend(part["companies"])
        employees.extend(part["employees"])
        vacations.extend(part["vacations"])
        certificates.extend(part["certificates"])
    if not companies:
        raise ValueError("Nenhuma empresa autorizada pôde ser extraída")
    for data, kind in zip(
        (companies, employees, vacations, certificates),
        ("companies", "employees", "vacations", "certificates"),
        strict=True,
    ):
        if len(data) > getattr(limits, kind):
            raise ValueError(f"Limite de registros excedido: {kind}")
    snapshot = {
        "snapshot_id": str(uuid4()),
        "version": version,
        "generated_at": datetime.now(UTC).isoformat(),
        "companies": sorted(companies, key=lambda row: (row["codi_emp"],)),
        "employees": sorted(employees, key=lambda row: (row["codi_emp"], row["i_empregados"])),
        "vacations": sorted(
            vacations,
            key=lambda row: (row["codi_emp"], row["i_empregados"], row["i_ferias_aquisitivos"]),
        ),
        "certificates": sorted(
            certificates,
            key=(
                (lambda row: (row["codi_emp"], row["i_empregados"], row["fonte_aso"], row["id_aso_origem"]))
                if version == 3
                else (lambda row: (row["codi_emp"], row["i_empregados"], row["i_atestado_ocupacional"]))
            ),
        ),
    }
    if version == 3:
        snapshot["fonte_aso"] = fonte_aso
        validated = validate_snapshot(snapshot, allow_v3=True)
    else:
        validated = validate_snapshot(snapshot)
    return (validated, failures) if return_failures else validated


def _extract_snapshot_for_scope(
    connection, scope, *, company_rows=None, classify_employee=None,
    after_companies=None, reference_date=None, snapshot_version=None, fonte_aso=None,
):
    """Núcleo interno: o chamador deve fornecer escopo validado e visão consistente."""
    version = VERSION if snapshot_version is None else snapshot_version
    if type(version) is not int or version not in (1, 2, 3):
        raise ValueError("Versão de snapshot incompatível")
    if version == 3:
        if type(fonte_aso) is not str or fonte_aso not in ASO_SOURCES_V3:
            raise ValueError("Fonte de ASO inválida")
        if type(reference_date) is not date:
            raise ValueError("Data de referência inválida")
    elif fonte_aso is not None and fonte_aso != "atestados_ocupacionais":
        raise ValueError("Fonte de ASO incompatível")
    limits = data_limits()
    if reference_date is not None:
        if type(reference_date) is not date or classify_employee is not None:
            raise ValueError("Data ou classificador funcional conflitante")
        classify_employee = lambda row: snapshot_status(row, version=version)
    if company_rows is None:
        company_rows = []
        for company in scope:
            rows = list_companies(connection, codi_emp=company, max_rows=limits.companies,
                                  include_inscription=version == 3)
            if len(rows) != 1 or type(rows[0].get("codi_emp")) is not int or rows[0]["codi_emp"] != company:
                raise ValueError("Empresa aprovada ausente ou divergente")
            company_rows.extend(rows)
    if after_companies is not None:
        after_companies(company_rows)
    employee_rows, vacation_rows, certificate_rows = [], [], []
    for company in scope:
        employee_options = {"max_rows": limits.employees, "codi_emp": company}
        if reference_date is not None:
            employee_options["reference_date"] = reference_date
        group = (
            list_employees(connection, **employee_options),
            list_vacation_periods(connection, codi_emp=company, max_rows=limits.vacations),
            (list_occupational_certificates_v3(connection, source=fonte_aso, codi_emp=company, max_rows=limits.certificates)
             if version == 3 else list_occupational_certificates(connection, codi_emp=company, max_rows=limits.certificates)),
        )
        source_table = "FOMONITORAMENTO_SAUDE_TRABALHADOR" if version == 3 and fonte_aso == "monitoramento_saude" else "FOEMPREGADOS_ATESTADOS_OCUPACIONAIS"
        for rows, table in zip(group, ("foempregados", "FOFERIAS_AQUISITIVOS", source_table), strict=True):
            if any(type(row.get("codi_emp")) is not int or row["codi_emp"] != company for row in rows):
                raise ValueError("Resultado fora do escopo de empresas")
            if len(rows) != _count(connection, table, company):
                raise ValueError("Consulta incompleta: contagem diferente da origem")
        employee_rows.extend(group[0])
        vacation_rows.extend(group[1])
        certificate_rows.extend(group[2])
        if (len(employee_rows) > limits.employees or len(vacation_rows) > limits.vacations
                or len(certificate_rows) > limits.certificates):
            raise ValueError("Limite de registros da extração excedido")
        if _count(connection, "geempre", company) != 1:
            raise ValueError("Contagem de empresa divergente")
    rows = (company_rows, employee_rows, vacation_rows, certificate_rows)
    for data, kind in zip(
        rows, ("companies", "employees", "vacations", "certificates"), strict=True
    ):
        if len(data) > getattr(limits, kind):
            raise ValueError(f"Limite de registros excedido: {kind}")
        if any(type(row.get("codi_emp")) is not int or row["codi_emp"] not in scope for row in data):
            raise ValueError("Resultado fora do escopo de empresas")
    if len(company_rows) != len(scope) or {row["codi_emp"] for row in company_rows} != set(scope):
        raise ValueError("Empresas divergentes do escopo aprovado")
    snapshot = {
        "snapshot_id": str(uuid4()),
        "version": version,
        "generated_at": datetime.now(UTC).isoformat(),
        "companies": sorted(
            [_snapshot_company(row, version) for row in company_rows],
            key=lambda row: (row["codi_emp"],),
        ),
        "employees": sorted(
            [
                {
                    "codi_emp": row["codi_emp"],
                    "i_empregados": row["i_empregados"],
                    "i_filiais": row["i_filiais"],
                    "nome": row["funcionario_nome"],
                    "situacao_funcional": _employee_status(row, classify_employee, version),
                }
                for row in employee_rows
            ],
            key=lambda row: (row["codi_emp"], row["i_empregados"]),
        ),
        "vacations": sorted(
            [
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
            key=lambda row: (
                row["codi_emp"],
                row["i_empregados"],
                row["i_ferias_aquisitivos"],
            ),
        ),
        "certificates": sorted(
            [
                {
                    "codi_emp": row["codi_emp"],
                    "i_empregados": row["i_empregados"],
                    **({"fonte_aso": fonte_aso, "id_aso_origem": row["id_aso_origem"]} if version == 3
                       else {"i_atestado_ocupacional": row["i_atestado_ocupacional"]}),
                    "data": _date(row["data"]),
                    "tipo": row["tipo"],
                    "data_vencimento": _date(row["data_vencimento"]),
                }
                for row in certificate_rows
            ],
            key=(
                (lambda row: (row["codi_emp"], row["i_empregados"], row["fonte_aso"], row["id_aso_origem"]))
                if version == 3
                else (lambda row: (row["codi_emp"], row["i_empregados"], row["i_atestado_ocupacional"]))
            ),
        ),
    }
    if version == 3:
        snapshot["fonte_aso"] = fonte_aso
        return validate_snapshot(snapshot, allow_v3=True)
    return validate_snapshot(snapshot)


def _extract_all_consistently_for_lab(
    connection_factory, *, reference_date=None, snapshot_version=None, pass_interval_seconds=0.0,
):
    """Somente laboratório: estabilidade observada por dupla leitura, sem prova para envio."""
    from integracao_bd_dominio.consistent import extract_double_read

    if extraction_scope_from_env().mode != "all":
        raise ValueError("Modo all explícito é obrigatório")

    def collect(current):
        companies = _discover_companies(current)
        scope = tuple(row["codi_emp"] for row in companies)
        snapshot = _extract_snapshot_for_scope(
            current, scope, company_rows=companies, reference_date=reference_date,
            snapshot_version=snapshot_version,
        )
        if snapshot["companies"] != companies or _discover_companies(current) != companies:
            raise ValueError("Catálogo de empresas divergente durante extração")
        return snapshot

    return extract_double_read(
        connection_factory,
        extract=collect,
        pass_interval_seconds=pass_interval_seconds,
        allow_v3=(snapshot_version == 3),
    )


def write_snapshot(snapshot, output_directory, *, allow_v3=False):
    """Publica JSON validado por substituição atômica no diretório configurado."""
    validate_snapshot(snapshot, allow_v3=allow_v3)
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
