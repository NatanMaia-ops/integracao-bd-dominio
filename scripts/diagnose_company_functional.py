"""Diagnóstico agregado restrito a uma empresa; não estabelece conexão."""

from datetime import date
from decimal import Decimal
import re

MAX_GROUPS = 256
MAX_COUNT = 2147483647

# O predicado e as chaves reproduzem employees.py; nenhuma linha individual
# atravessa a fronteira do coletor. Os vínculos ambíguos não entram nos totais
# funcionais, mas são contados na primeira consulta.
BASE = """WITH base AS (
 SELECT e.codi_emp, e.i_empregados, e.i_filiais, e.admissao,
 (SELECT COUNT(*) FROM bethadba.foempregados d
  WHERE d.codi_emp=e.codi_emp AND d.i_empregados=e.i_empregados) AS duplicidade,
 (SELECT COUNT(*) FROM bethadba.fofiliais f JOIN bethadba.geempre g ON g.codi_emp=f.codi_emp
  WHERE f.codi_emp=e.codi_emp AND f.i_filiais=e.i_filiais) AS caminho,
 (SELECT COUNT(*) FROM bethadba.foafastamentos a WHERE a.codi_emp=e.codi_emp
  AND a.i_empregados=e.i_empregados AND a.data_real <= ? AND (a.data_fim IS NULL OR a.data_fim >= ?)) AS vigentes,
 (SELECT MIN(a.i_afastamentos) FROM bethadba.foafastamentos a WHERE a.codi_emp=e.codi_emp
  AND a.i_empregados=e.i_empregados AND a.data_real <= ? AND (a.data_fim IS NULL OR a.data_fim >= ?)) AS codigo
 FROM bethadba.foempregados e WHERE e.codi_emp = ?
) """
COMPANY_SQL = 'SELECT COUNT(*) FROM bethadba.geempre WHERE codi_emp = ?'
EMPLOYEES_SQL = BASE + """SELECT COUNT(*),
 COALESCE(SUM(CASE WHEN duplicidade > 1 THEN 1 ELSE 0 END),0),
 COALESCE(SUM(CASE WHEN caminho = 0 THEN 1 ELSE 0 END),0),
 COALESCE(SUM(CASE WHEN caminho > 1 THEN 1 ELSE 0 END),0),
 COALESCE(SUM(CASE WHEN admissao <= ? THEN 1 ELSE 0 END),0),
 COALESCE(SUM(CASE WHEN duplicidade=1 AND caminho=1 AND vigentes=0 THEN 1 ELSE 0 END),0),
 COALESCE(SUM(CASE WHEN duplicidade=1 AND caminho=1 AND vigentes=1 THEN 1 ELSE 0 END),0),
 COALESCE(SUM(CASE WHEN duplicidade=1 AND caminho=1 AND vigentes>1 THEN 1 ELSE 0 END),0),
 COALESCE(SUM(CASE WHEN duplicidade=1 AND caminho=1 AND vigentes=1 AND (codigo IS NULL OR codigo NOT IN (1,5,6,7,8,9,18,32,59)) THEN 1 ELSE 0 END),0),
 COALESCE(SUM(CASE WHEN duplicidade=1 AND caminho=1 AND vigentes=1 AND codigo=1 THEN 1 ELSE 0 END),0),
 (SELECT COUNT(*) FROM (SELECT codi_emp, i_empregados FROM base GROUP BY codi_emp, i_empregados) identidades),
 (SELECT COUNT(*) FROM (SELECT codi_emp, i_empregados FROM base GROUP BY codi_emp, i_empregados HAVING COUNT(*) > 1) duplicados),
 COALESCE(SUM(CASE WHEN duplicidade=1 AND caminho=1 THEN 1 ELSE 0 END),0)
 FROM base"""
STATUS_SQL = BASE + """SELECT codigo, COUNT(*) FROM base
 WHERE duplicidade=1 AND caminho=1 AND vigentes=1 GROUP BY codigo ORDER BY codigo"""
VACATIONS_SQL = BASE + """SELECT
 (SELECT COUNT(*) FROM base e WHERE e.duplicidade=1 AND e.caminho=1 AND EXISTS
  (SELECT 1 FROM bethadba.foferias_aquisitivos v WHERE v.codi_emp=e.codi_emp AND v.i_empregados=e.i_empregados)),
 (SELECT COUNT(*) FROM base e WHERE e.duplicidade=1 AND e.caminho=1 AND e.vigentes=1 AND e.codigo=1 AND EXISTS
  (SELECT 1 FROM bethadba.foferias_aquisitivos v WHERE v.codi_emp=e.codi_emp AND v.i_empregados=e.i_empregados)),
 COUNT(*), COALESCE(SUM(CASE WHEN e.vigentes=1 AND e.codigo=1 THEN 1 ELSE 0 END),0),
 SUM(v.dias_gozados), SUM(CASE WHEN e.vigentes=1 AND e.codigo=1 THEN v.dias_gozados ELSE NULL END),
 COALESCE(SUM(CASE WHEN v.dias_gozados IS NULL THEN 1 ELSE 0 END),0),
 COALESCE(SUM(CASE WHEN e.vigentes=1 AND e.codigo=1 AND v.dias_gozados IS NULL THEN 1 ELSE 0 END),0)
 FROM bethadba.foferias_aquisitivos v JOIN base e ON v.codi_emp=e.codi_emp AND v.i_empregados=e.i_empregados
 WHERE v.codi_emp=? AND e.duplicidade=1 AND e.caminho=1"""
PERIODS_SQL = BASE + """SELECT v.situacao, COUNT(*), SUM(v.dias_gozados),
 COALESCE(SUM(CASE WHEN e.vigentes=1 AND e.codigo=1 THEN 1 ELSE 0 END),0),
 SUM(CASE WHEN e.vigentes=1 AND e.codigo=1 THEN v.dias_gozados ELSE NULL END),
 COALESCE(SUM(CASE WHEN v.dias_gozados IS NULL THEN 1 ELSE 0 END),0),
 COALESCE(SUM(CASE WHEN e.vigentes=1 AND e.codigo=1 AND v.dias_gozados IS NULL THEN 1 ELSE 0 END),0)
 FROM bethadba.foferias_aquisitivos v JOIN base e ON v.codi_emp=e.codi_emp AND v.i_empregados=e.i_empregados
 WHERE v.codi_emp=? AND e.duplicidade=1 AND e.caminho=1 GROUP BY v.situacao ORDER BY v.situacao"""

EMP_FIELDS = ('linhas_cadastradas', 'linhas_vinculos_duplicados', 'caminho_ausente', 'caminho_multiplo', 'linhas_admitidas_ate_data', 'situacao_ausente', 'situacao_unica', 'situacao_multipla', 'situacao_desconhecida', 'trabalhando_provisorio', 'identidades_vinculos', 'identidades_duplicadas', 'vinculos_elegiveis')
VAC_FIELDS = ('empregados_com_periodos', 'trabalhando_com_periodos', 'periodos', 'periodos_trabalhando', 'dias_gozados', 'dias_gozados_trabalhando', 'dias_nulos', 'dias_nulos_trabalhando')


def inputs(company, reference_date):
    if type(company) is not str or not company.isascii() or not company.isdecimal() or len(company) > 10 or str(int(company)) != company or not 1 <= int(company) <= MAX_COUNT:
        raise ValueError('Empresa inválida')
    if type(reference_date) is not str:
        raise ValueError('Data inválida')
    day = date.fromisoformat(reference_date)
    if day.isoformat() != reference_date:
        raise ValueError('Data inválida')
    return int(company), day


def _decimal(value):
    if value is None:
        return None
    if not isinstance(value, Decimal) or not value.is_finite() or len(str(value)) > 64:
        raise ValueError('Decimal inválido')
    return format(value, 'f')


def validate(report, company, day):
    if type(report) is not dict or set(report) != {'empresa', 'data_base', 'interpretacao', 'comparacao', 'empregados', 'codigos_situacao', 'ferias', 'situacoes_periodos'}:
        raise ValueError('Resultado inválido')
    if report['empresa'] != company or type(report['empresa']) is not int or report['data_base'] != day.isoformat() or report['interpretacao'] != 'PROVISORIA':
        raise ValueError('Resultado inválido')
    def count(n):
        if type(n) is not int or not 0 <= n <= MAX_COUNT:
            raise ValueError('Contador inválido')
    def dec(v):
        if v is not None and (type(v) is not str or len(v) > 64 or re.fullmatch(r'-?\d+(?:\.\d+)?', v) is None):
            raise ValueError('Decimal inválido')
    for key, fields in (('empregados', EMP_FIELDS), ('ferias', VAC_FIELDS)):
        row = report[key]
        if type(row) is not dict or set(row) != set(fields):
            raise ValueError('Resultado inválido')
        for field in fields:
            dec(row[field]) if field.startswith('dias_gozados') else count(row[field])
    for key, fields in (('codigos_situacao', {'codigo', 'quantidade'}), ('situacoes_periodos', {'codigo', 'quantidade', 'dias_gozados', 'quantidade_trabalhando', 'dias_gozados_trabalhando', 'dias_nulos', 'dias_nulos_trabalhando'})):
        rows = report[key]
        if type(rows) is not list or len(rows) > MAX_GROUPS:
            raise ValueError('Resultado inválido')
        seen = set()
        for row in rows:
            if type(row) is not dict or set(row) != fields:
                raise ValueError('Resultado inválido')
            code = row['codigo']
            if code is not None and (type(code) is not int or not -MAX_COUNT <= code <= MAX_COUNT):
                raise ValueError('Código inválido')
            if code in seen:
                raise ValueError('Código duplicado')
            seen.add(code)
            count(row['quantidade'])
            if key == 'situacoes_periodos':
                count(row['quantidade_trabalhando'])
                count(row['dias_nulos']); count(row['dias_nulos_trabalhando'])
                if row['quantidade_trabalhando'] > row['quantidade']:
                    raise ValueError('Resultado inválido')
                dec(row['dias_gozados']); dec(row['dias_gozados_trabalhando'])
    if sum(row['quantidade'] for row in report['codigos_situacao']) != report['empregados']['situacao_unica'] or sum(row['quantidade'] for row in report['situacoes_periodos']) != report['ferias']['periodos'] or sum(row['quantidade_trabalhando'] for row in report['situacoes_periodos']) != report['ferias']['periodos_trabalhando']:
        raise ValueError('Totais divergentes')
    e, f, periods = report['empregados'], report['ferias'], report['situacoes_periodos']
    if (e['linhas_admitidas_ate_data'] > e['linhas_cadastradas'] or e['identidades_vinculos'] > e['linhas_cadastradas'] or e['identidades_duplicadas'] > e['identidades_vinculos'] or e['linhas_vinculos_duplicados'] > e['linhas_cadastradas'] or e['vinculos_elegiveis'] > e['identidades_vinculos'] - e['identidades_duplicadas'] or e['situacao_ausente'] + e['situacao_unica'] + e['situacao_multipla'] != e['vinculos_elegiveis'] or e['situacao_desconhecida'] > e['situacao_unica'] or e['trabalhando_provisorio'] > e['situacao_unica'] or f['empregados_com_periodos'] > e['vinculos_elegiveis'] or f['trabalhando_com_periodos'] > min(e['trabalhando_provisorio'], f['empregados_com_periodos']) or f['empregados_com_periodos'] > f['periodos'] or f['trabalhando_com_periodos'] > f['periodos_trabalhando'] or f['periodos_trabalhando'] > f['periodos']):
        raise ValueError('Totais inconsistentes')
    expected = 'LIMITADA' if e['linhas_vinculos_duplicados'] or e['caminho_ausente'] or e['caminho_multiplo'] else 'SEM_ANOMALIAS_DE_VINCULO'
    if report['comparacao'] != expected:
        raise ValueError('Comparação inconsistente')
    for suffix, total in (('', 'periodos'), ('_trabalhando', 'periodos_trabalhando')):
        nulls, amount = 'dias_nulos' + suffix, 'dias_gozados' + suffix
        if sum(row[nulls] for row in periods) != f[nulls] or f[nulls] > f[total]:
            raise ValueError('Nulos inconsistentes')
        for row in periods:
            n = row['quantidade' + suffix]
            if row[nulls] > n or (row[amount] is None) != (row[nulls] == n):
                raise ValueError('Nulos inconsistentes')
        values = [Decimal(row[amount]) for row in periods if row[amount] is not None]
        if (f[amount] is None) != (not values) or (values and sum(values, Decimal(0)) != Decimal(f[amount])):
            raise ValueError('Somas inconsistentes')


def collect(connection, verifier, *, company, day):
    if type(company) is not int or not 1 <= company <= MAX_COUNT or type(day) is not date:
        raise ValueError('Entrada inválida')
    evidence = verifier.collect(connection)
    required = {'geempre': ('codi_emp',), 'fofiliais': ('codi_emp', 'i_filiais'),
                'foempregados': ('codi_emp', 'i_empregados', 'i_filiais', 'admissao'),
                'foafastamentos': ('codi_emp', 'i_empregados', 'i_afastamentos', 'data_real', 'data_fim'),
                'foferias_aquisitivos': ('codi_emp', 'i_empregados', 'i_ferias_aquisitivos', 'situacao', 'dias_gozados')}
    for table, columns in required.items():
        entry = evidence['tabelas'][table]
        if entry.get('estado') != 'CONFIRMADO' or any(entry['colunas'][c].get('estado') != 'CONFIRMADO' for c in columns):
            raise ValueError('Metadados insuficientes')
        if table != 'foafastamentos' and entry.get('chave_primaria_candidata') != 'CONFIRMADO':
            raise ValueError('Chave não confirmada')
    for relation in ('empregado_filial', 'afastamento_empregado', 'ferias_empregado'):
        if evidence['relacionamentos'].get(relation) != 'CONFIRMADO':
            raise ValueError('Relacionamento não confirmado')
    cursor = connection.cursor()
    try:
        cursor.execute(COMPANY_SQL, (company,))
        rows = cursor.fetchmany(2)
        if len(rows) != 1 or tuple(rows[0]) != (1,):
            raise ValueError('Empresa ausente ou ambígua')
        params = (day, day, day, day, company)
        cursor.execute(EMPLOYEES_SQL, params + (day,))
        rows = cursor.fetchmany(2)
        if len(rows) != 1 or len(rows[0]) != len(EMP_FIELDS):
            raise ValueError('Resultado inválido')
        employees = dict(zip(EMP_FIELDS, rows[0]))
        cursor.execute(STATUS_SQL, params)
        status = [{'codigo': r[0], 'quantidade': r[1]} for r in cursor.fetchmany(MAX_GROUPS + 1)]
        cursor.execute(VACATIONS_SQL, params + (company,))
        rows = cursor.fetchmany(2)
        if len(rows) != 1 or len(rows[0]) != len(VAC_FIELDS):
            raise ValueError('Resultado inválido')
        vacation = dict(zip(VAC_FIELDS, rows[0]))
        for field in ('dias_gozados', 'dias_gozados_trabalhando'):
            vacation[field] = _decimal(vacation[field])
        cursor.execute(PERIODS_SQL, params + (company,))
        periods = [{'codigo': r[0], 'quantidade': r[1], 'dias_gozados': _decimal(r[2]),
                    'quantidade_trabalhando': r[3], 'dias_gozados_trabalhando': _decimal(r[4]),
                    'dias_nulos': r[5], 'dias_nulos_trabalhando': r[6]}
                   for r in cursor.fetchmany(MAX_GROUPS + 1)]
        report = {'empresa': company, 'data_base': day.isoformat(), 'interpretacao': 'PROVISORIA',
                  'comparacao': 'LIMITADA' if employees['linhas_vinculos_duplicados'] or employees['caminho_ausente'] or employees['caminho_multiplo'] else 'SEM_ANOMALIAS_DE_VINCULO',
                  'empregados': employees, 'codigos_situacao': status, 'ferias': vacation, 'situacoes_periodos': periods}
        validate(report, company, day)
        return report
    finally:
        cursor.close()
