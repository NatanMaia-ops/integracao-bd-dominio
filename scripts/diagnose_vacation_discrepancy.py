"""Agregados complementares; correspondência com a interface não comprovada."""

from decimal import Decimal, localcontext
import re

FIELDS = ('trabalhando_sem_persistidos', 'trabalhando_sem_selecionaveis',
          'periodos_persistidos_empresa', 'periodos_selecionaveis',
          'sem_situacao_com_periodos', 'periodos_sem_situacao')

# BASE pertence ao coletor P2 e é fornecida pelo chamador; nenhuma entrada é SQL.
SQL_SUFFIX = """SELECT
 COALESCE(SUM(CASE WHEN duplicidade=1 AND caminho=1 AND vigentes=1 AND codigo=1
  AND NOT EXISTS (SELECT 1 FROM bethadba.foferias_aquisitivos v WHERE v.codi_emp=base.codi_emp AND v.i_empregados=base.i_empregados) THEN 1 ELSE 0 END),0),
 COALESCE(SUM(CASE WHEN duplicidade=1 AND caminho=1 AND vigentes=1 AND codigo=1
  AND NOT EXISTS (SELECT 1 FROM bethadba.foferias_aquisitivos v WHERE v.codi_emp=base.codi_emp AND v.i_empregados=base.i_empregados) THEN 1 ELSE 0 END),0),
 (SELECT COUNT(*) FROM bethadba.foferias_aquisitivos v WHERE v.codi_emp=?),
 (SELECT COUNT(*) FROM bethadba.foferias_aquisitivos v JOIN base e ON v.codi_emp=e.codi_emp AND v.i_empregados=e.i_empregados WHERE v.codi_emp=? AND e.duplicidade=1 AND e.caminho=1),
 COALESCE(SUM(CASE WHEN duplicidade=1 AND caminho=1 AND vigentes=0 AND EXISTS
  (SELECT 1 FROM bethadba.foferias_aquisitivos v WHERE v.codi_emp=base.codi_emp AND v.i_empregados=base.i_empregados) THEN 1 ELSE 0 END),0),
 COALESCE(SUM(CASE WHEN duplicidade=1 AND caminho=1 AND vigentes=0 THEN
  (SELECT COUNT(*) FROM bethadba.foferias_aquisitivos v WHERE v.codi_emp=base.codi_emp AND v.i_empregados=base.i_empregados) ELSE 0 END),0)
 FROM base"""


def validate(report, company, day, functional):
    if type(report) is not dict or set(report) != {'versao', 'execucao', 'diagnostico', 'correspondencia', 'interpretacao', 'agregados', 'distribuicao'}:
        raise ValueError('Contrato invalido')
    if (report['versao'] != 1 or type(report['versao']) is not int or report['execucao'] != 'CONCLUIDA'
            or report['diagnostico'] != 'EXECUTADO' or report['correspondencia'] != 'INCONCLUSIVA'
            or report['interpretacao'] != 'PROVISORIA'):
        raise ValueError('Estado invalido')
    data = report['agregados']
    if type(data) is not dict or set(data) != set(FIELDS) | {'trabalhando', 'sem_situacao', 'periodos_trabalhando', 'dias_nulos', 'dias_nulos_trabalhando', 'dias_gozados', 'dias_gozados_trabalhando'}:
        raise ValueError('Agregados invalidos')
    for key, n in data.items():
        if key.startswith('dias_gozados'):
            continue
        if type(n) is not int or not 0 <= n <= functional.MAX_COUNT:
            raise ValueError('Contador invalido')
    if (data['trabalhando_sem_persistidos'] != data['trabalhando_sem_selecionaveis']
        or data['trabalhando_sem_persistidos'] > data['trabalhando']
        or data['periodos_selecionaveis'] > data['periodos_persistidos_empresa']
        or data['sem_situacao_com_periodos'] > data['sem_situacao']
        or data['sem_situacao_com_periodos'] > data['periodos_sem_situacao']):
        raise ValueError('Contadores inconsistentes')
    rows = report['distribuicao']
    if type(rows) is not list or len(rows) > functional.MAX_GROUPS:
        raise ValueError('Distribuicao invalida')
    seen = set()
    totals = [0, 0, 0, 0]
    sums = [Decimal(0), Decimal(0)]
    sums_present = [False, False]
    for row in rows:
        keys = {'codigo', 'quantidade', 'dias_gozados', 'quantidade_trabalhando', 'dias_gozados_trabalhando', 'dias_nulos', 'dias_nulos_trabalhando'}
        if type(row) is not dict or set(row) != keys:
            raise ValueError('Distribuicao invalida')
        code = row['codigo']
        if code is not None and (type(code) is not int or abs(code) > functional.MAX_COUNT):
            raise ValueError('Codigo invalido')
        if code in seen:
            raise ValueError('Codigo duplicado')
        seen.add(code)
        for i, suffix in enumerate(('', '_trabalhando')):
            n, nulls, amount = row['quantidade'+suffix], row['dias_nulos'+suffix], row['dias_gozados'+suffix]
            if type(n) is not int or type(nulls) is not int or not 0 <= nulls <= n <= functional.MAX_COUNT:
                raise ValueError('Contador invalido')
            if (amount is None) != (nulls == n):
                raise ValueError('Nulos inconsistentes')
            if amount is not None:
                if type(amount) is not str or len(amount)>64 or re.fullmatch(r'-?\d+(?:\.\d+)?', amount) is None:
                    raise ValueError('Decimal invalido')
                value=Decimal(amount)
                if not value.is_finite():
                    raise ValueError('Decimal invalido')
                with localcontext() as ctx:
                    ctx.prec = 140
                    sums[i] += value
                sums_present[i] = True
            totals[i] += n
            totals[i+2] += nulls
        if (row['quantidade_trabalhando'] > row['quantidade'] or row['dias_nulos_trabalhando'] > row['dias_nulos']
                or row['quantidade_trabalhando'] - row['dias_nulos_trabalhando'] > row['quantidade'] - row['dias_nulos']):
            raise ValueError('Subconjunto invalido')
    if (totals != [data['periodos_selecionaveis'], data['periodos_trabalhando'], data['dias_nulos'], data['dias_nulos_trabalhando']]
            or totals[1] > totals[0]):
        raise ValueError('Totais inconsistentes')
    for i, field in enumerate(('dias_gozados', 'dias_gozados_trabalhando')):
        value = data[field]
        if (value is None) != (not sums_present[i]):
            raise ValueError('Soma invalida')
        if value is not None and (type(value) is not str or len(value) > 64 or re.fullmatch(r'-?\d+(?:\.\d+)?', value) is None or Decimal(value) != sums[i]):
            raise ValueError('Soma invalida')


def collect(connection, verifier, functional, *, company, day):
    # P2 confirma empresa, metadados e relacionamentos antes das consultas próprias.
    original = functional.collect(connection, verifier, company=company, day=day)
    cursor = connection.cursor()
    try:
        cursor.execute(functional.BASE + SQL_SUFFIX, (day, day, day, day, company, company, company))
        rows = cursor.fetchmany(2)
        if len(rows) != 1 or len(rows[0]) != len(FIELDS):
            raise ValueError('Resultado invalido')
        extra = dict(zip(FIELDS, rows[0]))
    finally:
        cursor.close()
    extra.update(trabalhando=original['empregados']['trabalhando_provisorio'],
                 sem_situacao=original['empregados']['situacao_ausente'])
    for field in ('periodos_trabalhando', 'dias_nulos', 'dias_nulos_trabalhando', 'dias_gozados', 'dias_gozados_trabalhando'):
        extra[field] = original['ferias'][field]
    if (extra['periodos_selecionaveis'] != original['ferias']['periodos'] or
            extra['trabalhando_sem_selecionaveis'] != extra['trabalhando'] - original['ferias']['trabalhando_com_periodos']):
        raise ValueError('Reconciliacao invalida')
    report = {'versao': 1, 'execucao': 'CONCLUIDA', 'diagnostico': 'EXECUTADO',
              'correspondencia': 'INCONCLUSIVA', 'interpretacao': 'PROVISORIA',
              'agregados': extra, 'distribuicao': original['situacoes_periodos']}
    validate(report, company, day, functional)
    return report
