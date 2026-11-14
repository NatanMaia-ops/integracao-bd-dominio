"""Consulta de ASOs, preservando os valores cadastrados no Domínio."""

from typing import Any

from integracao_bd_dominio.queries import execute_query_as_dicts


def list_occupational_certificates(
    connection: Any,
    *,
    codi_emp: int | None = None,
    i_filiais: int | None = None,
    max_rows: int | None = None,
) -> list[dict[str, Any]]:
    """Lista ASOs por (codi_emp, i_empregados, i_atestado_ocupacional).

    Preserva históricos, tipos e vencimentos nulos, sem classificar a situação
    funcional ou calcular datas. Retorna somente ASOs com empregado, filial
    e empresa correspondentes; não representa funcionários sem ASO.
    Sem empresa, o filtro de filial abrange todas as empresas. O chamador
    mantém a conexão; a infraestrutura fecha o cursor inclusive em falhas.
    """
    sql = """
        SELECT
            aso.CODI_EMP AS codi_emp,
            empresa.nome_emp AS empresa_nome,
            emp.i_filiais AS i_filiais,
            aso.I_EMPREGADOS AS i_empregados,
            emp.nome AS funcionario_nome,
            aso.I_ATESTADO_OCUPACIONAL AS i_atestado_ocupacional,
            aso.DATA AS data,
            aso.TIPO AS tipo,
            aso.DATA_VENCIMENTO AS data_vencimento
        FROM bethadba.FOEMPREGADOS_ATESTADOS_OCUPACIONAIS AS aso
        JOIN bethadba.foempregados AS emp
            ON aso.CODI_EMP = emp.codi_emp
            AND aso.I_EMPREGADOS = emp.i_empregados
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

    sql += " ORDER BY aso.CODI_EMP, aso.I_EMPREGADOS, aso.I_ATESTADO_OCUPACIONAL"

    return execute_query_as_dicts(connection, sql, tuple(parameters), max_rows=max_rows)
