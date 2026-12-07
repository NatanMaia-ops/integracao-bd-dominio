"""Pré-verificação de propriedades, sem configurar isolamento."""

QUERIES = ("SELECT DB_PROPERTY('SnapshotIsolationState')",
           "SELECT CONNECTION_PROPERTY('isolation_level')")


def _normalize(value, allowed):
    if type(value) is not str:
        return 'INDETERMINADO'
    return allowed.get(value.strip().lower(), 'INDETERMINADO')


def validate(report):
    if type(report) is not dict or set(report) != {'versao', 'execucao', 'identidade', 'disponibilidade_snapshot', 'isolamento_observado', 'consistencia_transacional'}:
        raise ValueError('Contrato invalido')
    if (type(report['versao']) is not int or report['versao'] != 1
        or report['execucao'] != 'CONCLUIDA' or report['identidade'] != 'CONFIRMADA'
        or report['disponibilidade_snapshot'] not in {'ON', 'OFF', 'TRANSICAO', 'INDETERMINADO'}
        or report['isolamento_observado'] not in {'SNAPSHOT', 'INDETERMINADO'}
        or report['consistencia_transacional'] != 'NAO_VERIFICADA'):
        raise ValueError('Contrato invalido')


def collect(connection):
    values = []
    for query in QUERIES:
        cursor = connection.cursor()
        try:
            cursor.execute(query)
            row = cursor.fetchone()
            if row is None or len(row) != 1:
                raise ValueError('Resposta invalida')
            values.append(row[0])
        finally:
            cursor.close()
    report = {'versao': 1, 'execucao': 'CONCLUIDA', 'identidade': 'CONFIRMADA',
              'disponibilidade_snapshot': _normalize(values[0], {'on': 'ON', 'off': 'OFF', 'in_transition_to_on': 'TRANSICAO', 'in_transition_to_off': 'TRANSICAO'}),
              'isolamento_observado': _normalize(values[1], {'snapshot': 'SNAPSHOT'}),
              'consistencia_transacional': 'NAO_VERIFICADA'}
    validate(report)
    return report
