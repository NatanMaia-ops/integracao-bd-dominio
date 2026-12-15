"""Confronto agregado fixo de ASOs; nenhuma linha individual é retornada."""

from datetime import date
import json

COMPANY = 6
REFERENCE_DATE = '2026-11-30'
MAX_ROWS = 512
MAX_COUNT = 2147483647
MAX_OUTPUT = 112 * 1024


def inputs(company, reference_date):
    if type(company) is not str or company != '6' or type(reference_date) is not str or reference_date != REFERENCE_DATE:
        raise ValueError('Escopo invalido')
    return COMPANY, REFERENCE_DATE


_WITH = """WITH p AS (SELECT CAST(? AS INTEGER) AS empresa, CAST(? AS DATE) AS dia),
base AS (
 SELECT e.codi_emp, e.i_empregados, e.admissao,
 (SELECT COUNT(*) FROM bethadba.foempregados d WHERE d.codi_emp=e.codi_emp AND d.i_empregados=e.i_empregados) AS duplicidade,
 (SELECT COUNT(*) FROM bethadba.fofiliais f JOIN bethadba.geempre g ON g.codi_emp=f.codi_emp WHERE f.codi_emp=e.codi_emp AND f.i_filiais=e.i_filiais) AS caminho,
 (SELECT COUNT(*) FROM bethadba.foafastamentos a, p WHERE a.codi_emp=e.codi_emp AND a.i_empregados=e.i_empregados AND a.data_real<=p.dia AND (a.data_fim IS NULL OR a.data_fim>=p.dia)) AS vigentes,
 (SELECT MIN(a.i_afastamentos) FROM bethadba.foafastamentos a, p WHERE a.codi_emp=e.codi_emp AND a.i_empregados=e.i_empregados AND a.data_real<=p.dia AND (a.data_fim IS NULL OR a.data_fim>=p.dia)) AS codigo
 FROM bethadba.foempregados e, p WHERE e.codi_emp=p.empresa),
trabalhadores AS (SELECT b.codi_emp,b.i_empregados FROM base b,p WHERE b.duplicidade=1 AND b.caminho=1 AND b.admissao<=p.dia AND b.vigentes=1 AND b.codigo=1),
src AS (
 SELECT CAST('atestado_ocupacional' AS VARCHAR(32)) AS fonte,a.codi_emp,a.i_empregados,a.i_atestado_ocupacional AS id_aso,a.data AS data_aso,a.tipo AS tipo,a.data_vencimento AS vencimento FROM bethadba.foempregados_atestados_ocupacionais a,p WHERE a.codi_emp=p.empresa
 UNION ALL
 SELECT CAST('monitoramento_saude' AS VARCHAR(32)),b.codi_emp,b.i_empregados,b.sequencial,b.data_aso,b.tipo_aso,b.vencimento_aso FROM bethadba.fomonitoramento_saude_trabalhador b,p WHERE b.codi_emp=p.empresa),
enriched AS (SELECT s.*, CASE
 WHEN (SELECT COUNT(*) FROM base b WHERE b.codi_emp=s.codi_emp AND b.i_empregados=s.i_empregados)>1 THEN 2
 ELSE COALESCE((SELECT MAX(b.caminho) FROM base b WHERE b.codi_emp=s.codi_emp AND b.i_empregados=s.i_empregados),0) END AS vinculos,
 CASE WHEN EXISTS (SELECT 1 FROM trabalhadores w WHERE w.codi_emp=s.codi_emp AND w.i_empregados=s.i_empregados) THEN 1 ELSE 0 END AS trabalhando FROM src s),
ident AS (SELECT fonte,codi_emp,i_empregados,id_aso,COUNT(*) AS n FROM src GROUP BY fonte,codi_emp,i_empregados,id_aso),
emp_aso AS (SELECT fonte,codi_emp,i_empregados FROM src GROUP BY fonte,codi_emp,i_empregados),
dim AS (SELECT CAST('atestado_ocupacional' AS VARCHAR(32)) AS fonte UNION ALL SELECT CAST('monitoramento_saude' AS VARCHAR(32)))
"""

_UNIVERSE = {
    'empresa_linhas': '(SELECT COUNT(*) FROM bethadba.geempre g,p WHERE g.codi_emp=p.empresa)',
    'linhas': '(SELECT COUNT(*) FROM base)',
    'identidades': '(SELECT COUNT(*) FROM (SELECT codi_emp,i_empregados FROM base GROUP BY codi_emp,i_empregados) x)',
    'identidades_duplicadas': '(SELECT COUNT(*) FROM (SELECT codi_emp,i_empregados FROM base GROUP BY codi_emp,i_empregados HAVING COUNT(*)>1) x)',
    'linhas_duplicadas': '(SELECT COUNT(*) FROM base WHERE duplicidade>1)',
    'caminho_ausente': '(SELECT COUNT(*) FROM base WHERE caminho=0)',
    'caminho_multiplo': '(SELECT COUNT(*) FROM base WHERE caminho>1)',
    'vinculos_validos': '(SELECT COUNT(*) FROM base WHERE duplicidade=1 AND caminho=1)',
    'admitidos_ate_data': '(SELECT COUNT(*) FROM base,p WHERE admissao<=p.dia)',
    'situacao_ausente': '(SELECT COUNT(*) FROM base WHERE duplicidade=1 AND caminho=1 AND vigentes=0)',
    'situacao_unica': '(SELECT COUNT(*) FROM base WHERE duplicidade=1 AND caminho=1 AND vigentes=1)',
    'situacao_multipla': '(SELECT COUNT(*) FROM base WHERE duplicidade=1 AND caminho=1 AND vigentes>1)',
    'trabalhando_provisorio': '(SELECT COUNT(*) FROM trabalhadores)',
}

_SOURCE = {
    'linhas': '(SELECT COUNT(*) FROM src s WHERE s.fonte=d.fonte)',
    'identidades': '(SELECT COUNT(*) FROM ident i WHERE i.fonte=d.fonte)',
    'identidades_duplicadas': '(SELECT COUNT(*) FROM ident i WHERE i.fonte=d.fonte AND i.n>1)',
    'linhas_excedentes': '(SELECT COALESCE(SUM(i.n-1),0) FROM ident i WHERE i.fonte=d.fonte AND i.n>1)',
    'empregados_distintos': '(SELECT COUNT(*) FROM emp_aso e WHERE e.fonte=d.fonte)',
    'vinculo_ausente': '(SELECT COUNT(*) FROM enriched s WHERE s.fonte=d.fonte AND s.vinculos=0)',
    'vinculo_valido': '(SELECT COUNT(*) FROM enriched s WHERE s.fonte=d.fonte AND s.vinculos=1)',
    'vinculo_multiplo': '(SELECT COUNT(*) FROM enriched s WHERE s.fonte=d.fonte AND s.vinculos>1)',
    'data_ate': '(SELECT COUNT(*) FROM src s,p WHERE s.fonte=d.fonte AND s.data_aso<=p.dia)',
    'data_futura': '(SELECT COUNT(*) FROM src s,p WHERE s.fonte=d.fonte AND s.data_aso>p.dia)',
    'data_ausente': '(SELECT COUNT(*) FROM src s WHERE s.fonte=d.fonte AND s.data_aso IS NULL)',
    'identidade_ausente': '(SELECT COUNT(*) FROM src s WHERE s.fonte=d.fonte AND (s.id_aso IS NULL OR s.i_empregados IS NULL))',
    'trabalhando_com_aso': '(SELECT COUNT(*) FROM trabalhadores w WHERE EXISTS (SELECT 1 FROM enriched s,p WHERE s.fonte=d.fonte AND s.codi_emp=w.codi_emp AND s.i_empregados=w.i_empregados AND s.vinculos=1 AND s.data_aso<=p.dia))',
    'trabalhando_asos': '(SELECT COUNT(*) FROM enriched s,p WHERE s.fonte=d.fonte AND s.trabalhando=1 AND s.vinculos=1 AND s.data_aso<=p.dia)',
    'vencimento_nulo': '(SELECT COUNT(*) FROM enriched s,p WHERE s.fonte=d.fonte AND s.trabalhando=1 AND s.vinculos=1 AND s.data_aso<=p.dia AND s.vencimento IS NULL)',
    'vencimento_preenchido': '(SELECT COUNT(*) FROM enriched s,p WHERE s.fonte=d.fonte AND s.trabalhando=1 AND s.vinculos=1 AND s.data_aso<=p.dia AND s.vencimento IS NOT NULL)',
    'vencimento_anterior': '(SELECT COUNT(*) FROM enriched s,p WHERE s.fonte=d.fonte AND s.trabalhando=1 AND s.vinculos=1 AND s.data_aso<=p.dia AND s.vencimento<s.data_aso)',
}

_exists_a = "EXISTS (SELECT 1 FROM enriched s,p WHERE s.fonte='atestado_ocupacional' AND s.codi_emp=w.codi_emp AND s.i_empregados=w.i_empregados AND s.vinculos=1 AND s.data_aso<=p.dia)"
_exists_b = "EXISTS (SELECT 1 FROM enriched s,p WHERE s.fonte='monitoramento_saude' AND s.codi_emp=w.codi_emp AND s.i_empregados=w.i_empregados AND s.vinculos=1 AND s.data_aso<=p.dia)"
_OVERLAP = {'ambas': f'{_exists_a} AND {_exists_b}', 'somente_a': f'{_exists_a} AND NOT {_exists_b}',
            'somente_b': f'NOT {_exists_a} AND {_exists_b}', 'nenhuma': f'NOT {_exists_a} AND NOT {_exists_b}'}

QUERY = _WITH + '\n UNION ALL\n'.join(
    [f"SELECT CAST('{name}' AS VARCHAR(64)) AS indicador,CAST('universo' AS VARCHAR(32)) AS fonte, CAST(NULL AS INTEGER) AS codigo, {expr} AS quantidade" for name, expr in _UNIVERSE.items()]
    + [f"SELECT CAST('{name}' AS VARCHAR(64)),d.fonte,CAST(NULL AS INTEGER),{expr} FROM dim d" for name, expr in _SOURCE.items()]
    + [f"SELECT CAST('{name}' AS VARCHAR(64)),CAST('comparacao' AS VARCHAR(32)),CAST(NULL AS INTEGER),(SELECT COUNT(*) FROM trabalhadores w WHERE {predicate})" for name, predicate in _OVERLAP.items()]
    + ["SELECT CAST('tipo' AS VARCHAR(64)),s.fonte,s.tipo,COUNT(*) FROM enriched s,p WHERE s.trabalhando=1 AND s.vinculos=1 AND s.data_aso<=p.dia GROUP BY s.fonte,s.tipo"])


def parse(rows):
    report = {'versao': 1, 'execucao': 'CONCLUIDA', 'identidade': 'CONFIRMADA', 'empresa': COMPANY,
              'data_base': REFERENCE_DATE, 'interpretacao_situacao': 'PROVISORIA',
              'consistencia_transacional': 'NAO_VERIFICADA', 'correspondencia_semantica': 'INCONCLUSIVA',
              'universo': {}, 'fontes': {name: {'tipos': []} for name in ('atestado_ocupacional', 'monitoramento_saude')},
              'comparacao_fontes': {}, 'comparacao_referencia_visual': {}}
    if type(rows) is not list or len(rows) > MAX_ROWS:
        raise ValueError('resultado invalido')
    for row in rows:
        if len(row) != 4:
            raise ValueError('resultado invalido')
        key, source, code, count = row
        if type(count) is not int or not 0 <= count <= MAX_COUNT:
            raise ValueError('contador invalido')
        if source == 'universo' and key in _UNIVERSE and code is None:
            target = report['universo']
        elif source == 'comparacao' and key in _OVERLAP and code is None:
            target = report['comparacao_fontes']
        elif source in report['fontes'] and key == 'tipo':
            if code is not None and (type(code) is not int or not -32768 <= code <= 32767):
                raise ValueError('codigo invalido')
            report['fontes'][source]['tipos'].append({'codigo': code, 'quantidade': count})
            continue
        elif source in report['fontes'] and key in _SOURCE and code is None:
            target = report['fontes'][source]
        else:
            raise ValueError('resultado invalido')
        if key in target:
            raise ValueError('resultado duplicado')
        target[key] = count
    for name, data in report['fontes'].items():
        if set(data) != set(_SOURCE) | {'tipos'}:
            raise ValueError('resultado incompleto')
        data['trabalhando_sem_aso'] = report['universo'].get('trabalhando_provisorio', -1) - data['trabalhando_com_aso']
        report['comparacao_referencia_visual'][name] = {
            'populacao_5': 'COMPATIVEL' if report['universo'].get('trabalhando_provisorio') == 5 else 'DIVERGENTE',
            'empregados_5': 'COMPATIVEL' if data['trabalhando_com_aso'] == 5 else 'DIVERGENTE',
            'asos_9': 'COMPATIVEL' if data['trabalhando_asos'] == 9 else 'DIVERGENTE',
            'frequencias_5_4': 'INCONCLUSIVA' if any(x['codigo'] is None for x in data['tipos']) else ('COMPATIVEL' if sorted(x['quantidade'] for x in data['tipos']) == [4, 5] else 'DIVERGENTE'),
        }
    validate(report)
    return report


def validate(report):
    if type(report) is not dict or set(report) != {'versao','execucao','identidade','empresa','data_base','interpretacao_situacao','consistencia_transacional','correspondencia_semantica','universo','fontes','comparacao_fontes','comparacao_referencia_visual'}:
        raise ValueError('contrato invalido')
    if (type(report['versao']) is not int or report['versao'] != 1 or report['execucao'] != 'CONCLUIDA' or report['identidade'] != 'CONFIRMADA'
        or type(report['empresa']) is not int or report['empresa'] != COMPANY or report['data_base'] != REFERENCE_DATE
        or report['interpretacao_situacao'] != 'PROVISORIA' or report['consistencia_transacional'] != 'NAO_VERIFICADA' or report['correspondencia_semantica'] != 'INCONCLUSIVA'):
        raise ValueError('estado invalido')
    u, sources, overlap = report['universo'], report['fontes'], report['comparacao_fontes']
    if type(u) is not dict or set(u) != set(_UNIVERSE) or type(sources) is not dict or set(sources) != {'atestado_ocupacional','monitoramento_saude'} or type(overlap) is not dict or set(overlap) != set(_OVERLAP):
        raise ValueError('contrato invalido')
    def count(value):
        if type(value) is not int or not 0 <= value <= MAX_COUNT:
            raise ValueError('contador invalido')
    for value in (*u.values(), *overlap.values()): count(value)
    if (u['empresa_linhas'] != 1 or u['identidades'] > u['linhas'] or u['identidades_duplicadas'] > u['identidades'] or
        any(u[field] > u['linhas'] for field in ('linhas_duplicadas', 'caminho_ausente', 'caminho_multiplo')) or
        u['caminho_ausente'] + u['caminho_multiplo'] > u['linhas'] or u['identidades_duplicadas'] > u['linhas_duplicadas'] or
        u['vinculos_validos'] > u['identidades'] - u['identidades_duplicadas'] or u['admitidos_ate_data'] > u['linhas'] or
        u['situacao_ausente'] + u['situacao_unica'] + u['situacao_multipla'] != u['vinculos_validos'] or
        u['trabalhando_provisorio'] > min(u['situacao_unica'], u['admitidos_ate_data']) or sum(overlap.values()) != u['trabalhando_provisorio']):
        raise ValueError('universo inconsistente')
    visual = report['comparacao_referencia_visual']
    if type(visual) is not dict or set(visual) != set(sources): raise ValueError('comparacao invalida')
    for name, data in sources.items():
        if type(data) is not dict or set(data) != set(_SOURCE) | {'tipos','trabalhando_sem_aso'}: raise ValueError('fonte invalida')
        for field in set(data) - {'tipos'}: count(data[field])
        if data['identidade_ausente'] != 0: raise ValueError('identidade incompleta')
        if (data['vinculo_ausente'] + data['vinculo_valido'] + data['vinculo_multiplo'] != data['linhas'] or
            data['data_ate'] + data['data_futura'] + data['data_ausente'] != data['linhas'] or
            data['identidades'] + data['linhas_excedentes'] != data['linhas'] or
            data['identidades_duplicadas'] > min(data['identidades'], data['linhas_excedentes']) or
            data['empregados_distintos'] > data['identidades'] or data['trabalhando_com_aso'] > data['empregados_distintos'] or
            data['trabalhando_com_aso'] + data['trabalhando_sem_aso'] != u['trabalhando_provisorio'] or
            data['trabalhando_com_aso'] > data['trabalhando_asos'] or data['trabalhando_asos'] > min(data['data_ate'], data['vinculo_valido']) or
            data['vencimento_nulo'] + data['vencimento_preenchido'] != data['trabalhando_asos'] or data['vencimento_anterior'] > data['vencimento_preenchido']):
            raise ValueError('fonte inconsistente')
        rows = data['tipos']
        if type(rows) is not list or len(rows) > MAX_ROWS: raise ValueError('tipos invalidos')
        seen = set()
        for row in rows:
            if type(row) is not dict or set(row) != {'codigo','quantidade'}: raise ValueError('tipo invalido')
            code = row['codigo']; count(row['quantidade'])
            if row['quantidade'] == 0: raise ValueError('grupo vazio')
            if code is not None and (type(code) is not int or not -32768 <= code <= 32767): raise ValueError('codigo invalido')
            if code in seen: raise ValueError('tipo duplicado')
            seen.add(code)
        if sum(row['quantidade'] for row in rows) != data['trabalhando_asos']: raise ValueError('tipos inconsistentes')
        expected = {'populacao_5': 'COMPATIVEL' if u['trabalhando_provisorio'] == 5 else 'DIVERGENTE',
                    'empregados_5': 'COMPATIVEL' if data['trabalhando_com_aso'] == 5 else 'DIVERGENTE',
                    'asos_9': 'COMPATIVEL' if data['trabalhando_asos'] == 9 else 'DIVERGENTE',
                    'frequencias_5_4': 'INCONCLUSIVA' if any(row['codigo'] is None for row in rows) else ('COMPATIVEL' if sorted(row['quantidade'] for row in rows) == [4,5] else 'DIVERGENTE')}
        if visual[name] != expected: raise ValueError('comparacao inconsistente')
    if overlap['ambas'] + overlap['somente_a'] != sources['atestado_ocupacional']['trabalhando_com_aso'] or overlap['ambas'] + overlap['somente_b'] != sources['monitoramento_saude']['trabalhando_com_aso']:
        raise ValueError('intersecao inconsistente')
    if len((json.dumps(report, ensure_ascii=True, sort_keys=True) + '\r\n').encode('utf-8')) > MAX_OUTPUT:
        raise ValueError('saida excedida')


def collect(connection, *, on_failure=None, on_sql_error=None):
    stage = 'aso_precondicao_falhou'
    try:
        cursor = connection.cursor()
    except Exception:
        if on_failure is not None:
            on_failure(stage)
        raise
    try:
        stage = 'aso_execucao_sql_falhou'
        try:
            cursor.execute(QUERY, (COMPANY, date.fromisoformat(REFERENCE_DATE)))
        except Exception as error:
            if on_sql_error is not None:
                on_sql_error(error)
            raise
        stage = 'aso_leitura_falhou'
        rows = list(cursor.fetchmany(MAX_ROWS + 1))
        stage = 'aso_contrato_falhou'
        return parse(rows)
    except Exception:
        if on_failure is not None:
            on_failure(stage)
        raise
    finally:
        try:
            cursor.close()
        except Exception:
            if on_failure is not None:
                on_failure('aso_fechamento_cursor_falhou')
            raise
