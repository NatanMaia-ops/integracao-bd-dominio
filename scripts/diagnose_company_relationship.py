"""Diagnóstico agregado de cardinalidade, sem registros individuais."""
QUERY = """WITH por_empregado AS (
 SELECT emp.codi_emp, emp.i_empregados,
  (SELECT COUNT(*) FROM bethadba.geempre empresa WHERE empresa.codi_emp=emp.codi_emp) AS direto,
  (SELECT COUNT(*) FROM bethadba.fofiliais filial JOIN bethadba.geempre empresa
   ON filial.codi_emp=empresa.codi_emp
   WHERE filial.codi_emp=emp.codi_emp AND filial.i_filiais=emp.i_filiais) AS filial
 FROM bethadba.foempregados emp
), duplicados AS (
 SELECT codi_emp, i_empregados FROM bethadba.foempregados
 GROUP BY codi_emp, i_empregados HAVING COUNT(*) > ?
)
SELECT COUNT(*), (SELECT COUNT(*) FROM duplicados),
 COALESCE(SUM(CASE WHEN direto=1 THEN 1 ELSE 0 END),0),
 COALESCE(SUM(CASE WHEN direto=0 THEN 1 ELSE 0 END),0),
 COALESCE(SUM(CASE WHEN direto>1 THEN 1 ELSE 0 END),0),
 COALESCE(SUM(CASE WHEN filial=1 THEN 1 ELSE 0 END),0),
 COALESCE(SUM(CASE WHEN filial=0 THEN 1 ELSE 0 END),0),
 COALESCE(SUM(CASE WHEN filial>1 THEN 1 ELSE 0 END),0)
FROM por_empregado"""

FIELDS = ('empregados', 'vinculos_duplicados', 'direto_unicos', 'direto_ausentes', 'direto_multiplos', 'filial_unicos', 'filial_ausentes', 'filial_multiplos')


def validate(report):
    if type(report) is not dict or set(report) != {'fk_direta', 'fk_filial', 'contadores'}:
        raise ValueError('Resultado inválido')
    if report['fk_direta'] not in ('CONFIRMADO', 'INCONCLUSIVO') or report['fk_filial'] not in ('CONFIRMADO', 'INCONCLUSIVO'):
        raise ValueError('Resultado inválido')
    counts = report['contadores']
    if type(counts) is not dict or set(counts) != set(FIELDS):
        raise ValueError('Resultado inválido')
    if any(type(counts[k]) is not int or not 0 <= counts[k] <= 2147483647 for k in FIELDS):
        raise ValueError('Resultado inválido')
    if any(counts[k] > counts['empregados'] for k in FIELDS[1:]):
        raise ValueError('Resultado inválido')
    if any(sum(counts[p + suffix] for suffix in ('_unicos', '_ausentes', '_multiplos')) != counts['empregados'] for p in ('direto', 'filial')):
        raise ValueError('Resultado inválido')


def collect(connection, verifier):
    evidence = verifier.collect(connection)
    required = {'geempre': ('codi_emp',), 'fofiliais': ('codi_emp', 'i_filiais'),
                'foempregados': ('codi_emp', 'i_empregados', 'i_filiais')}
    for table, columns in required.items():
        entry = evidence['tabelas'][table]
        if entry.get('estado') != 'CONFIRMADO' or entry.get('chave_primaria_candidata') != 'CONFIRMADO' or any(entry['colunas'][c].get('estado') != 'CONFIRMADO' for c in columns):
            raise ValueError('Metadados insuficientes')
    cursor = connection.cursor()
    try:
        cursor.execute(QUERY, (1,))
        rows = cursor.fetchmany(2)
        if len(rows) != 1 or len(rows[0]) != len(FIELDS):
            raise ValueError('Resultado inválido')
        report = {'fk_direta': evidence['relacionamentos']['empregado_empresa'],
                  'fk_filial': evidence['relacionamentos']['empregado_filial'],
                  'contadores': dict(zip(FIELDS, rows[0]))}
        validate(report)
        return report
    finally:
        cursor.close()
