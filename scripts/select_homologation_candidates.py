"""Coletor agregado em preparação; não abre conexão nem é comando de produção."""
from datetime import date


QUERY = """WITH filiais_unicas AS (
    SELECT codi_emp, i_filiais
    FROM bethadba.fofiliais
    GROUP BY codi_emp, i_filiais
    HAVING COUNT(*) = 1
), empresas_unicas AS (
    SELECT codi_emp
    FROM bethadba.geempre
    GROUP BY codi_emp
    HAVING COUNT(*) = 1
)
SELECT TOP 5 filial.codi_emp,
    COUNT(*) AS admitidos,
    SUM(CASE WHEN EXISTS (SELECT 1 FROM bethadba.foempregados_atestados_ocupacionais a
        WHERE a.codi_emp=e.codi_emp AND a.i_empregados=e.i_empregados) THEN 1 ELSE 0 END) AS com_aso,
    SUM(CASE WHEN EXISTS (SELECT 1 FROM bethadba.foferias_aquisitivos f
        WHERE f.codi_emp=e.codi_emp AND f.i_empregados=e.i_empregados) THEN 1 ELSE 0 END) AS com_ferias
FROM bethadba.foempregados e
JOIN filiais_unicas filial
    ON filial.codi_emp=e.codi_emp AND filial.i_filiais=e.i_filiais
JOIN empresas_unicas g ON g.codi_emp=filial.codi_emp
WHERE filial.codi_emp > ? AND e.admissao IS NOT NULL AND e.admissao <= ?
GROUP BY filial.codi_emp
HAVING SUM(CASE WHEN EXISTS (SELECT 1 FROM bethadba.foempregados_atestados_ocupacionais a
    WHERE a.codi_emp=e.codi_emp AND a.i_empregados=e.i_empregados) THEN 1 ELSE 0 END) > 0
AND SUM(CASE WHEN EXISTS (SELECT 1 FROM bethadba.foferias_aquisitivos f
    WHERE f.codi_emp=e.codi_emp AND f.i_empregados=e.i_empregados) THEN 1 ELSE 0 END) > 0
ORDER BY filial.codi_emp"""


def inputs(after, reference_date):
    if type(after) is not int or not 0 <= after <= 2147483647:
        raise ValueError('Cursor inválido')
    if type(reference_date) is not str:
        raise ValueError('Data inválida')
    day = date.fromisoformat(reference_date)
    if day.isoformat() != reference_date:
        raise ValueError('Data inválida')
    return after, day


def validate(report, after):
    if type(report) is not dict or set(report) != {'candidatas'} or type(report['candidatas']) is not list or len(report['candidatas']) > 5:
        raise ValueError('Resultado inválido')
    previous = after
    for row in report['candidatas']:
        if type(row) is not dict or set(row) != {'codi_emp', 'com_admissao', 'com_aso', 'com_ferias'}:
            raise ValueError('Resultado inválido')
        code, admitted, aso, vacation = (row[k] for k in ('codi_emp', 'com_admissao', 'com_aso', 'com_ferias'))
        if any(type(v) is not int for v in (code, admitted, aso, vacation)) or not previous < code <= 2147483647 or not (1 <= aso <= admitted <= 2147483647 and 1 <= vacation <= admitted):
            raise ValueError('Resultado inválido')
        previous = code


def collect(connection, verifier, *, after, reference_date):
    after, day = inputs(after, reference_date)
    evidence = verifier.collect(connection)
    # A FK direta empregado->empresa pode estar ausente. O caminho formal
    # escolhido exige empregado->filial; a ligação filial->empresa é observada
    # pelo codi_emp da filial contra a chave empresarial confirmada.
    for name in ('empregado_filial', 'aso_empregado', 'ferias_empregado'):
        if evidence['relacionamentos'].get(name) != 'CONFIRMADO':
            raise ValueError('Relacionamento não confirmado')
    for table, columns in {'geempre': ('codi_emp',), 'fofiliais': ('codi_emp', 'i_filiais'),
                           'foempregados': ('codi_emp', 'i_empregados', 'i_filiais', 'admissao'),
                           'foempregados_atestados_ocupacionais': ('codi_emp', 'i_empregados'),
                           'foferias_aquisitivos': ('codi_emp', 'i_empregados')}.items():
        entry = evidence['tabelas'][table]
        if entry.get('estado') != 'CONFIRMADO' or any(entry['colunas'][name].get('estado') != 'CONFIRMADO' for name in columns):
            raise ValueError('Metadados não confirmados')
        if table in {'geempre', 'fofiliais', 'foempregados'} and entry.get('chave_primaria_candidata') != 'CONFIRMADO':
            raise ValueError('Chave do caminho empresarial não confirmada')
    cursor = connection.cursor()
    try:
        cursor.execute(QUERY, (after, day))
        rows = cursor.fetchmany(6)
        if len(rows) > 5:
            raise ValueError('Limite excedido')
        result = []
        previous = after
        for row in rows:
            if len(row) != 4 or any(type(value) is not int for value in row):
                raise ValueError('Resultado inválido')
            code, admitted, aso, vacation = row
            if not previous < code <= 2147483647 or not (1 <= aso <= admitted and 1 <= vacation <= admitted):
                raise ValueError('Resultado inválido')
            result.append({'codi_emp': code, 'com_admissao': admitted, 'com_aso': aso, 'com_ferias': vacation})
            previous = code
        report = {'candidatas': result}
        validate(report, after)
        return report
    finally:
        cursor.close()
