"""Agregados de duas datas; requer conexão já protegida pelo chamador."""
from datetime import date
from decimal import Decimal
import json
import re

MAX_OUTPUT = 112 * 1024

QUERY = '''WITH parametros AS (
 SELECT CAST(? AS INTEGER) AS empresa, CAST(? AS DATE) AS data1, CAST(? AS DATE) AS data2
), identidades AS (
 SELECT e.codi_emp,e.i_empregados,COUNT(*) AS linhas,MIN(e.i_filiais) AS filial,MIN(e.admissao) AS admissao,
 SUM(CASE WHEN (SELECT COUNT(*) FROM bethadba.fofiliais f JOIN bethadba.geempre g ON g.codi_emp=f.codi_emp WHERE f.codi_emp=e.codi_emp AND f.i_filiais=e.i_filiais)=0 THEN 1 ELSE 0 END) AS caminho_zero,
 SUM(CASE WHEN (SELECT COUNT(*) FROM bethadba.fofiliais f JOIN bethadba.geempre g ON g.codi_emp=f.codi_emp WHERE f.codi_emp=e.codi_emp AND f.i_filiais=e.i_filiais)=1 THEN 1 ELSE 0 END) AS caminho_um,
 SUM(CASE WHEN (SELECT COUNT(*) FROM bethadba.fofiliais f JOIN bethadba.geempre g ON g.codi_emp=f.codi_emp WHERE f.codi_emp=e.codi_emp AND f.i_filiais=e.i_filiais)>1 THEN 1 ELSE 0 END) AS caminho_varios
 FROM bethadba.foempregados e, parametros p WHERE e.codi_emp=p.empresa GROUP BY e.codi_emp,e.i_empregados
), caminhos AS (
 SELECT i.*, (SELECT COUNT(*) FROM bethadba.fofiliais f JOIN bethadba.geempre g ON g.codi_emp=f.codi_emp
 WHERE f.codi_emp=i.codi_emp AND f.i_filiais=i.filial) AS caminhos FROM identidades i
), situacoes AS (
 SELECT c.*,p.data1,p.data2,
 (SELECT COUNT(*) FROM bethadba.foafastamentos a WHERE a.codi_emp=c.codi_emp AND a.i_empregados=c.i_empregados AND a.data_real<=p.data1 AND (a.data_fim IS NULL OR a.data_fim>=p.data1)) AS n1,
 (SELECT MIN(a.i_afastamentos) FROM bethadba.foafastamentos a WHERE a.codi_emp=c.codi_emp AND a.i_empregados=c.i_empregados AND a.data_real<=p.data1 AND (a.data_fim IS NULL OR a.data_fim>=p.data1)) AS c1,
 (SELECT COUNT(*) FROM bethadba.foafastamentos a WHERE a.codi_emp=c.codi_emp AND a.i_empregados=c.i_empregados AND a.data_real<=p.data2 AND (a.data_fim IS NULL OR a.data_fim>=p.data2)) AS n2,
 (SELECT MIN(a.i_afastamentos) FROM bethadba.foafastamentos a WHERE a.codi_emp=c.codi_emp AND a.i_empregados=c.i_empregados AND a.data_real<=p.data2 AND (a.data_fim IS NULL OR a.data_fim>=p.data2)) AS c2
 FROM caminhos c, parametros p
), periodos AS (
 SELECT v.situacao,v.dias_gozados,s.linhas,s.caminhos,s.n1,s.c1,s.n2,s.c2,s.admissao,s.data1,s.data2
 FROM bethadba.foferias_aquisitivos v JOIN parametros p ON v.codi_emp=p.empresa
 LEFT JOIN situacoes s ON s.codi_emp=v.codi_emp AND s.i_empregados=v.i_empregados
)
'''

_POP = {
 'linhas': 'COALESCE(SUM(linhas),0)', 'identidades': 'COUNT(*)',
 'identidades_ausentes': 'COALESCE(SUM(CASE WHEN i_empregados IS NULL THEN linhas ELSE 0 END),0)',
 'identidades_duplicadas': 'COALESCE(SUM(CASE WHEN linhas>1 THEN 1 ELSE 0 END),0)',
 'linhas_excedentes': 'COALESCE(SUM(CASE WHEN linhas>1 THEN linhas-1 ELSE 0 END),0)',
 'caminho_ausente': 'COALESCE(SUM(caminho_zero),0)',
 'caminho_unico': 'COALESCE(SUM(caminho_um),0)',
 'caminho_multiplo': 'COALESCE(SUM(caminho_varios),0)',
 'vinculos_validos': 'COALESCE(SUM(CASE WHEN linhas=1 AND caminhos=1 AND i_empregados IS NOT NULL THEN 1 ELSE 0 END),0)',
}
_VALID = 'linhas=1 AND caminhos=1 AND i_empregados IS NOT NULL'


def _sum(condition):
    return f'COALESCE(SUM(CASE WHEN {condition} THEN 1 ELSE 0 END),0)'


_parts = [f"SELECT CAST('populacao' AS VARCHAR(32)) AS grupo, CAST('{name}' AS VARCHAR(64)) AS indicador, CAST(NULL AS INTEGER) AS codigo, {expr} AS quantidade, CAST(NULL AS DECIMAL(28,6)) AS valor FROM situacoes" for name, expr in _POP.items()]
for n in (1, 2):
    working = f'{_VALID} AND n{n}=1 AND c{n}=1'
    conditions = {'admitidos': f'{_VALID} AND admissao<=data{n}', 'ausente': f'{_VALID} AND n{n}=0',
                  'unica': f'{_VALID} AND n{n}=1', 'multipla': f'{_VALID} AND n{n}>1',
                  'trabalhando': working, 'trabalhando_admitidos': f'{working} AND admissao<=data{n}',
                  'com_periodos': f'{working} AND EXISTS (SELECT 1 FROM bethadba.foferias_aquisitivos v WHERE v.codi_emp=situacoes.codi_emp AND v.i_empregados=situacoes.i_empregados)',
                  'sem_periodos': f'{working} AND NOT EXISTS (SELECT 1 FROM bethadba.foferias_aquisitivos v WHERE v.codi_emp=situacoes.codi_emp AND v.i_empregados=situacoes.i_empregados)'}
    _parts.extend(f"SELECT 'data{n}','{key}',NULL,{_sum(cond)},NULL FROM situacoes" for key, cond in conditions.items())
    _parts.append(f"SELECT 'data{n}','codigo',c{n},COUNT(*),NULL FROM situacoes WHERE {_VALID} AND n{n}=1 GROUP BY c{n}")
    _parts.append(f"SELECT 'ferias','trabalhando_data{n}',NULL,{_sum(f'linhas=1 AND caminhos=1 AND n{n}=1 AND c{n}=1')},NULL FROM periodos")
    _parts.append(f"SELECT 'ferias','trabalhando_admitidos_data{n}',NULL,{_sum(f'linhas=1 AND caminhos=1 AND n{n}=1 AND c{n}=1 AND admissao<=data{n}')},NULL FROM periodos")
    _parts.append(f"SELECT 'ferias','dias_nulos_trabalhando_data{n}',NULL,{_sum(f'linhas=1 AND caminhos=1 AND n{n}=1 AND c{n}=1 AND dias_gozados IS NULL')},NULL FROM periodos")
    _parts.append(f"SELECT 'ferias','dias_trabalhando_data{n}',NULL,COUNT(CASE WHEN linhas=1 AND caminhos=1 AND n{n}=1 AND c{n}=1 THEN dias_gozados END),SUM(CASE WHEN linhas=1 AND caminhos=1 AND n{n}=1 AND c{n}=1 THEN dias_gozados END) FROM periodos")
_w1 = 'CASE WHEN n1=1 AND c1=1 THEN 1 ELSE 0 END=1'
_w2 = 'CASE WHEN n2=1 AND c2=1 THEN 1 ELSE 0 END=1'
for key, cond in {'permanencia': f'{_w1} AND {_w2}', 'entrada': f'NOT ({_w1}) AND {_w2}', 'saida': f'{_w1} AND NOT ({_w2})', 'fora': f'NOT ({_w1}) AND NOT ({_w2})', 'mudanca_quantidade_situacoes': '(CASE WHEN n1=0 THEN 0 WHEN n1=1 THEN 1 ELSE 2 END)<>(CASE WHEN n2=0 THEN 0 WHEN n2=1 THEN 1 ELSE 2 END)'}.items():
    _parts.append(f"SELECT 'transicoes','{key}',NULL,{_sum(f'{_VALID} AND {cond}')},NULL FROM situacoes")
for first_state, first_test in (('ausente', 'n1=0'), ('unica', 'n1=1'), ('multipla', 'n1>1')):
    for second_state, second_test in (('ausente', 'n2=0'), ('unica', 'n2=1'), ('multipla', 'n2>1')):
        _parts.append(f"SELECT 'transicoes','{first_state}_para_{second_state}',NULL,{_sum(f'{_VALID} AND {first_test} AND {second_test}')},NULL FROM situacoes")
for key, cond in {'persistidos': '1=1', 'validos': 'linhas=1 AND caminhos=1', 'ausentes': 'linhas IS NULL', 'ambiguos': 'linhas IS NOT NULL AND (linhas<>1 OR caminhos<>1)', 'dias_nulos': 'dias_gozados IS NULL'}.items():
    _parts.append(f"SELECT 'ferias','{key}',NULL,{_sum(cond)},NULL FROM periodos")
_parts += ["SELECT 'ferias','dias_gozados',NULL,COUNT(dias_gozados),SUM(dias_gozados) FROM periodos", "SELECT 'distribuicao','situacao',situacao,COUNT(*),SUM(dias_gozados) FROM periodos GROUP BY situacao", "SELECT 'nulos','situacao',situacao,SUM(CASE WHEN dias_gozados IS NULL THEN 1 ELSE 0 END),NULL FROM periodos GROUP BY situacao"]
QUERY += '\nUNION ALL\n'.join(_parts)


def validate(report, *, company, first, second):
    def check(condition):
        if not condition: raise ValueError('Contrato agregado inválido')
    def fields(obj, expected):
        check(type(obj) is dict and set(obj) == set(expected))
    def count(value):
        check(type(value) is int and 0 <= value <= 2147483647)
    def decimal(value):
        check(type(value) is str and len(value) <= 64 and re.fullmatch(r'-?\d+(?:\.\d+)?', value) is not None)
        number = Decimal(value)
        check(number.is_finite())
        return number
    check(type(company) is int and company > 0)
    try:
        check(all(type(x) is str and date.fromisoformat(x).isoformat() == x for x in (first, second)) and first <= second)
    except (ValueError, TypeError):
        raise ValueError('Data inválida') from None
    fields(report, {'versao','empresa','primeira_data','segunda_data','execucao','interpretacao_situacao','consistencia_transacional','correspondencia_visual','populacao','data1','data2','transicoes','ferias','distribuicao'})
    check(type(report['versao']) is int and report['versao'] == 1 and type(report['empresa']) is int and report['empresa'] == company and report['primeira_data'] == first and report['segunda_data'] == second)
    check(report['execucao'] == 'CONCLUIDA' and report['interpretacao_situacao'] == 'PROVISORIA' and report['consistencia_transacional'] == 'NAO_VERIFICADA' and report['correspondencia_visual'] == 'INCONCLUSIVA')
    p = report['populacao']; fields(p, _POP)
    for v in p.values(): count(v)
    check(p['linhas'] == p['identidades'] + p['linhas_excedentes'])
    check(p['linhas'] == p['caminho_ausente'] + p['caminho_unico'] + p['caminho_multiplo'])
    check(p['identidades_duplicadas'] <= p['linhas_excedentes'] and p['vinculos_validos'] <= min(p['caminho_unico'], p['identidades']-p['identidades_duplicadas'], p['linhas']-p['identidades_ausentes']))
    check(p['identidades_ausentes'] <= p['linhas'])
    states = ('ausente','unica','multipla'); data_fields = {'admitidos','ausente','unica','multipla','trabalhando','trabalhando_admitidos','com_periodos','sem_periodos','codigos'}
    for name in ('data1','data2'):
        d = report[name]; fields(d, data_fields)
        for k in data_fields - {'codigos'}: count(d[k])
        check(sum(d[s] for s in states) == p['vinculos_validos'])
        check(d['admitidos'] <= p['vinculos_validos'] and d['trabalhando'] <= d['unica'] and d['trabalhando_admitidos'] <= min(d['trabalhando'],d['admitidos']) and d['com_periodos'] + d['sem_periodos'] == d['trabalhando'])
        check(type(d['codigos']) is list and len(d['codigos']) <= 256)
        seen=set(); total=0; code_one=0
        for row in d['codigos']:
            fields(row, {'codigo','quantidade'}); code=row['codigo']; count(row['quantidade'])
            check(code is None or type(code) is int and -2147483648 <= code <= 2147483647)
            check(code not in seen); seen.add(code); total += row['quantidade']
            if code == 1: code_one=row['quantidade']
        check(total == d['unica'] and code_one == d['trabalhando'])
    t=report['transicoes']; matrix={a+'_para_'+b for a in states for b in states}
    fields(t, matrix | {'permanencia','entrada','saida','fora','mudanca_quantidade_situacoes'})
    for v in t.values(): count(v)
    for state in states:
        check(sum(t[state+'_para_'+b] for b in states) == report['data1'][state])
        check(sum(t[a+'_para_'+state] for a in states) == report['data2'][state])
    check(t['mudanca_quantidade_situacoes'] == sum(t[a+'_para_'+b] for a in states for b in states if a != b))
    check(sum(t[k] for k in ('permanencia','entrada','saida','fora')) == p['vinculos_validos'])
    check(t['permanencia']+t['saida']==report['data1']['trabalhando'] and t['permanencia']+t['entrada']==report['data2']['trabalhando'])
    check(t['permanencia'] <= t['unica_para_unica'])
    f=report['ferias']; fields(f, {'persistidos','validos','ausentes','ambiguos','dias_nulos','dias_gozados'} | {x+str(n) for n in (1,2) for x in ('trabalhando_data','trabalhando_admitidos_data','dias_nulos_trabalhando_data','dias_trabalhando_data')})
    for k,v in f.items():
        if k == 'dias_gozados' or k.startswith('dias_trabalhando_data'): continue
        count(v)
    check(f['persistidos'] == f['validos']+f['ausentes']+f['ambiguos'] and f['dias_nulos'] <= f['persistidos'])
    check((f['dias_gozados'] is None) == (f['dias_nulos'] == f['persistidos']))
    if f['dias_gozados'] is not None: decimal(f['dias_gozados'])
    for n in (1,2):
        periods=f[f'trabalhando_data{n}']; nulls=f[f'dias_nulos_trabalhando_data{n}']; amount=f[f'dias_trabalhando_data{n}']
        check(periods <= f['validos'] and f[f'trabalhando_admitidos_data{n}'] <= periods and nulls <= periods and report[f'data{n}']['com_periodos'] <= periods)
        check((amount is None) == (nulls == periods))
        if amount is not None: decimal(amount)
    check(type(report['distribuicao']) is list and len(report['distribuicao']) <= 256)
    seen=set(); amounts=[]; periods=0; nulls=0
    for row in report['distribuicao']:
        fields(row, {'codigo','quantidade','dias_nulos','dias_gozados'}); code=row['codigo']
        check(code is None or type(code) is int and -2147483648 <= code <= 2147483647)
        check(code not in seen); seen.add(code); count(row['quantidade']); count(row['dias_nulos']); check(row['dias_nulos'] <= row['quantidade'])
        check((row['dias_gozados'] is None) == (row['dias_nulos'] == row['quantidade']))
        if row['dias_gozados'] is not None: amounts.append(decimal(row['dias_gozados']))
        periods += row['quantidade']; nulls += row['dias_nulos']
    check(periods == f['persistidos'] and nulls == f['dias_nulos'])
    if amounts:
        from decimal import localcontext
        with localcontext() as ctx:
            ctx.prec = 160
            check(sum(amounts, Decimal(0)) == decimal(f['dias_gozados']))
    try:
        check(len(json.dumps(report, ensure_ascii=False, allow_nan=False).encode('utf-8')) + 2 <= MAX_OUTPUT)
    except (TypeError, ValueError):
        raise ValueError('Contrato agregado inválido') from None
    return report


def collect(connection, *, company, first, second):
    if type(company) is not int or company < 1:
        raise ValueError('Empresa inválida')
    try:
        if any(type(value) is not str or date.fromisoformat(value).isoformat() != value for value in (first, second)) or first > second:
            raise ValueError
        dates = (date.fromisoformat(first), date.fromisoformat(second))
    except (ValueError, TypeError):
        raise ValueError('Data inválida') from None
    cursor = connection.cursor()
    try:
        cursor.execute(QUERY, (company, *dates))
        rows = cursor.fetchmany(513)
    finally:
        cursor.close()
    if len(rows) > 512:
        raise ValueError('Limite excedido')
    report = {'versao': 1, 'empresa': company, 'primeira_data': first, 'segunda_data': second,
              'execucao': 'CONCLUIDA', 'interpretacao_situacao': 'PROVISORIA',
              'consistencia_transacional': 'NAO_VERIFICADA', 'correspondencia_visual': 'INCONCLUSIVA',
              'populacao': {}, 'data1': {'codigos': []}, 'data2': {'codigos': []}, 'transicoes': {}, 'ferias': {}, 'distribuicao': []}
    nulls = {}; seen = set(); nonnull = {}
    for group, name, code, count, value in rows:
        if group not in ('populacao', 'data1', 'data2', 'transicoes', 'ferias', 'distribuicao', 'nulos') or type(count) is not int or count < 0:
            raise ValueError('Agregado inválido')
        identity = (group, name, code)
        if identity in seen: raise ValueError('Agregado duplicado')
        seen.add(identity)
        if group in ('distribuicao', 'nulos'):
            if name != 'situacao': raise ValueError('Agregado inválido')
        elif name == 'codigo':
            if group not in ('data1', 'data2'): raise ValueError('Agregado inválido')
        elif code is not None:
            raise ValueError('Agregado inválido')
        if value is not None:
            if type(value) not in (int, Decimal): raise ValueError('Decimal inválido')
            value = Decimal(value)
            if not value.is_finite(): raise ValueError('Decimal inválido')
            value = str(value)
        if group == 'nulos':
            if code in nulls: raise ValueError('Agregado duplicado')
            nulls[code] = count
        elif group == 'distribuicao': report[group].append({'codigo': code, 'quantidade': count, 'dias_gozados': value})
        elif name == 'codigo': report[group]['codigos'].append({'codigo': code, 'quantidade': count})
        elif name == 'dias_gozados' or name.startswith('dias_trabalhando_data'):
            report[group][name] = value
            nonnull[name] = count
        elif name in report[group]: raise ValueError('Agregado duplicado')
        else: report[group][name] = count
    if len(nulls) != len(report['distribuicao']): raise ValueError('Distribuição incompleta')
    for item in report['distribuicao']:
        if item['codigo'] not in nulls: raise ValueError('Distribuição incompleta')
        item['dias_nulos'] = nulls[item['codigo']]
    if nonnull.get('dias_gozados') != report['ferias'].get('persistidos', -1) - report['ferias'].get('dias_nulos', -1):
        raise ValueError('Contagem de dias inconsistente')
    for n in (1, 2):
        if nonnull.get(f'dias_trabalhando_data{n}') != report['ferias'].get(f'trabalhando_data{n}', -1) - report['ferias'].get(f'dias_nulos_trabalhando_data{n}', -1):
            raise ValueError('Contagem de dias inconsistente')
    return validate(report, company=company, first=first, second=second)
