"""Consulta de períodos aquisitivos, preservando os valores do Domínio."""

from typing import Any

from integracao_bd_dominio.queries import execute_query_as_dicts


def list_vacation_periods(
    connection: Any,
    *,
    codi_emp: int | None = None,
    i_filiais: int | None = None,
    max_rows: int | None = None,
) -> list[dict[str, Any]]:
    """Lista períodos pela identidade (codi_emp, i_empregados, i_ferias_aquisitivos).

    Inclui históricos, sem interpretar situação ou calcular saldo. Os JOINs
    exigem empregado, filial e empresa correspondentes. Sem empresa, o filtro
    de filial abrange todas as empresas. O chamador mantém a conexão;
    execute_query_as_dicts fecha o cursor inclusive em falhas.
    """
    sql = """
        SELECT
            periodo.CODI_EMP AS codi_emp,
            empresa.nome_emp AS empresa_nome,
            emp.i_filiais AS i_filiais,
            periodo.I_EMPREGADOS AS i_empregados,
            emp.nome AS funcionario_nome,
            periodo.I_FERIAS_AQUISITIVOS AS i_ferias_aquisitivos,
            periodo.DATA_INICIO AS data_inicio,
            periodo.DATA_FIM AS data_fim,
            periodo.LIMITE_PARA_GOZO AS limite_para_gozo,
            periodo.DIAS_DIREITO AS dias_direito,
            periodo.DIAS_GOZADOS AS dias_gozados,
            periodo.DIAS_ABONO AS dias_abono,
            periodo.SITUACAO AS situacao
        FROM bethadba.FOFERIAS_AQUISITIVOS AS periodo
        JOIN bethadba.foempregados AS emp
            ON periodo.CODI_EMP = emp.codi_emp
            AND periodo.I_EMPREGADOS = emp.i_empregados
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

    sql += (
        " ORDER BY periodo.CODI_EMP, periodo.I_EMPREGADOS, periodo.I_FERIAS_AQUISITIVOS"
    )

    return execute_query_as_dicts(connection, sql, tuple(parameters), max_rows=max_rows)
