"""Consulta de funcionários, sem interpretação da situação do vínculo."""

from typing import Any

from integracao_bd_dominio.queries import execute_query_as_dicts


def list_employees(
    connection: Any,
    *,
    codi_emp: int | None = None,
    i_filiais: int | None = None,
    max_rows: int | None = None,
) -> list[dict[str, Any]]:
    """Lista vínculos identificados por (codi_emp, i_empregados).

    Sem empresa, o filtro de filial vale para todas as empresas. Os JOINs
    exigem empresa e filial correspondentes no cadastro. A conexão pertence
    ao chamador; apenas o cursor é fechado pela infraestrutura de consultas.
    """
    sql = """
        SELECT
            emp.codi_emp AS codi_emp,
            empresa.nome_emp AS empresa_nome,
            emp.i_filiais AS i_filiais,
            filial.nome AS filial_nome,
            emp.i_empregados AS i_empregados,
            emp.nome AS funcionario_nome,
            emp.matricula AS matricula,
            emp.admissao AS admissao
        FROM bethadba.foempregados AS emp
        JOIN bethadba.fofiliais AS filial
            ON emp.codi_emp = filial.codi_emp
            AND emp.i_filiais = filial.i_filiais
        JOIN bethadba.geempre AS empresa
            ON filial.codi_emp = empresa.codi_emp
    """
    conditions = []
    parameters = []

    if codi_emp is not None:
        conditions.append("emp.codi_emp = ?")
        parameters.append(codi_emp)

    if i_filiais is not None:
        conditions.append("emp.i_filiais = ?")
        parameters.append(i_filiais)

    if conditions:
        sql += " WHERE " + " AND ".join(conditions)

    sql += " ORDER BY emp.codi_emp, emp.i_empregados"

    return execute_query_as_dicts(connection, sql, tuple(parameters), max_rows=max_rows)
