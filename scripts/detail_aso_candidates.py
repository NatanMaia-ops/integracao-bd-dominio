"""Metadados das quatro tabelas autorizadas; não consulta linhas funcionais."""
import json
import re

OWNER = 'bethadba'
TABLES = ('FOMONITORAMENTO_SAUDE_TRABALHADOR',
          'FOMONITORAMENTO_SAUDE_TRABALHADOR_EXAMES',
          'FOMONITORAMENTO_SAUDE_TRABALHADOR_ENVIOS_ESOCIAL',
          'FOEMPREGADOS_ATESTADOS_OCUPACIONAIS')
SECTIONS = ('colunas', 'pk', 'fks_saida', 'fks_entrada')
MAX_COLUMNS, MAX_PK, MAX_FK, MAX_TABLE_ROWS = 128, 32, 128, 128
MAX_BYTES = 112 * 1024


def _identifier(value):
    if type(value) is not str or re.fullmatch(r'[A-Za-z0-9_]{1,128}', value, flags=re.ASCII) is None:
        raise ValueError('identificador indisponivel')
    return value.upper()


def _type_name(value):
    if type(value) is not str or re.fullmatch(r'[A-Za-z0-9_ ]{1,128}', value, flags=re.ASCII) is None or not value.strip():
        raise ValueError('tipo indisponivel')
    return value.strip().upper()


def _encoded(report):
    return (json.dumps(report, ensure_ascii=True, sort_keys=True) + '\r\n').encode('utf-8')


def _section(state='NAO_EXECUTADA', rows=None):
    return {'estado': state, 'linhas': rows}


def _fetch(cursor, method, limit, **kwargs):
    try:
        rows = getattr(cursor, method)(**kwargs).fetchmany(limit + 1)
        if len(rows) > limit:
            return 'TRUNCADA', None, len(rows)
        return 'EXECUTADA', rows, len(rows)
    except Exception:
        return 'INDISPONIVEL', None, 0


def _match(row, name):
    return len(row) > 2 and type(row[1]) is str and row[1].casefold() == OWNER and type(row[2]) is str and row[2].upper() == name


def _fk_rows(rows, name, direction):
    groups, external = {}, False
    for r in rows:
        if direction == 'SAIDA':
            if not (type(r[5]) is str and r[5].casefold() == OWNER and type(r[6]) is str and r[6].upper() == name):
                continue
        else:
            if not (type(r[1]) is str and r[1].casefold() == OWNER and type(r[2]) is str and r[2].upper() == name):
                continue
        if not (type(r[1]) is str and r[1] and type(r[5]) is str and r[5]):
            raise ValueError('proprietario desconhecido')
        if r[1].casefold() != OWNER or r[5].casefold() != OWNER:
            external = True
            continue
        other = _identifier(r[2] if direction == 'SAIDA' else r[6])
        fkname = _identifier(r[11])
        if type(r[8]) is not int or r[8] < 1:
            raise ValueError('ordem invalida')
        groups.setdefault((other, fkname), []).append((r[8], _identifier(r[7]), _identifier(r[3])))
    result = []
    if external:
        result.append({'externa': True, 'objeto': None, 'componentes': []})
    for (other, _), components in sorted(groups.items()):
        if sorted(x[0] for x in components) != list(range(1, len(components) + 1)):
            raise ValueError('ordem invalida')
        result.append({'externa': False, 'objeto': other,
                       'componentes': [{'ordem': n, 'origem': fk, 'destino': pk} for n, fk, pk in sorted(components)]})
    if len({json.dumps(item, sort_keys=True) for item in result}) != len(result):
        raise ValueError('relacionamento ambiguo')
    return result


def _reduce(report):
    if len(_encoded(report)) <= MAX_BYTES:
        return
    if 'SAIDA' not in report['limites_atingidos']:
        report['limites_atingidos'].append('SAIDA')
    # Lowest priority first; the main incoming FK is below the exam structure.
    order = [(i, key) for i in (3, 2) for key in ('fks_entrada', 'fks_saida', 'pk', 'colunas')]
    order += [(0, 'fks_entrada')]
    order += [(1, key) for key in ('fks_entrada', 'fks_saida', 'pk', 'colunas')]
    order += [(0, key) for key in ('fks_saida', 'pk', 'colunas')]
    for index, key in order:
        if len(_encoded(report)) <= MAX_BYTES:
            break
        section = report['objetos'][index]['secoes'][key]
        if section['linhas'] is not None:
            section.update(estado='OMITIDA_ORCAMENTO', linhas=None)
    if len(_encoded(report)) > MAX_BYTES:
        raise ValueError('envelope excedido')
    report['completude'] = 'INCOMPLETA'


def collect(connection):
    report = {'versao': 1, 'execucao': 'CONCLUIDA', 'identidade': 'CONFIRMADA',
              'completude': 'SEM_TRUNCAMENTO_DETECTADO', 'visibilidade_catalogo': 'NAO_COMPROVADA',
              'consistencia_transacional': 'NAO_VERIFICADA', 'correspondencia_semantica': 'INCONCLUSIVA',
              'objetos_solicitados': len(TABLES), 'objetos_identificados': 0, 'objetos': [], 'limites_atingidos': []}
    cursor = connection.cursor()
    try:
        for name in TABLES:
            obj = {'nome': name, 'proprietario': OWNER, 'tipo': None, 'identificacao': 'NAO_EXECUTADA',
                   'secoes': {field: _section() for field in SECTIONS}}
            report['objetos'].append(obj)
            state, rows, _ = _fetch(cursor, 'tables', MAX_TABLE_ROWS, table=name, schema=OWNER)
            if state != 'EXECUTADA':
                obj['identificacao'] = state
                if state == 'TRUNCADA' and 'TABELAS' not in report['limites_atingidos']: report['limites_atingidos'].append('TABELAS')
                continue
            matches = [r for r in rows if _match(r, name) and len(r) > 3 and type(r[3]) is str and r[3].upper() == 'TABLE']
            if len(matches) != 1:
                obj['identificacao'] = 'AUSENTE_OU_INVISIVEL' if not matches else 'INDISPONIVEL'
                continue
            obj['tipo'], obj['identificacao'] = 'TABLE', 'IDENTIFICADO'
            report['objetos_identificados'] += 1
            fk_count = 0
            for field, method, limit, args in (
                ('colunas', 'columns', MAX_COLUMNS, {'table': name, 'schema': OWNER}),
                ('pk', 'primaryKeys', MAX_PK, {'table': name, 'schema': OWNER}),
                ('fks_saida', 'foreignKeys', MAX_FK, {'foreignTable': name, 'foreignSchema': OWNER}),
                ('fks_entrada', 'foreignKeys', MAX_FK, {'table': name, 'schema': OWNER}),
            ):
                if field.startswith('fks_'):
                    if fk_count > MAX_FK:
                        # A linha extra anterior já provou truncamento; não
                        # examinar novas linhas de FK para este objeto.
                        obj['secoes'][field] = _section('NAO_EXECUTADA')
                        continue
                    limit = MAX_FK - fk_count
                state, rows, count = _fetch(cursor, method, limit, **args)
                if field.startswith('fks_'):
                    fk_count += count
                    if fk_count > MAX_FK:
                        state, rows = 'TRUNCADA', None
                if state == 'TRUNCADA':
                    label = {'colunas': 'COLUNAS', 'pk': 'PK', 'fks_saida': 'FK', 'fks_entrada': 'FK'}[field]
                    if label not in report['limites_atingidos']: report['limites_atingidos'].append(label)
                if state == 'EXECUTADA':
                    try:
                        if field == 'colunas':
                            result = [{'nome': _identifier(r[3]), 'tipo': _type_name(r[5]),
                                       'nulidade': {0: 'NAO_NULO', 1: 'NULO_PERMITIDO'}.get(r[10], 'INDETERMINADA') if type(r[10]) is int else 'INDETERMINADA',
                                       'ordinal': r[16] if len(r) > 16 and type(r[16]) is int and r[16] > 0 else None}
                                      for r in rows if _match(r, name)]
                            if len({x['nome'] for x in result}) != len(result): raise ValueError('duplicada')
                        elif field == 'pk':
                            parts = [(r[4], _identifier(r[3])) for r in rows if _match(r, name)]
                            if any(type(n) is not int for n, _ in parts) or sorted(n for n, _ in parts) != list(range(1, len(parts)+1)):
                                raise ValueError('ordem invalida')
                            result = [col for _, col in sorted(parts)]
                            if len(set(result)) != len(result): raise ValueError('pk duplicada')
                        else:
                            result = _fk_rows(rows, name, 'SAIDA' if field == 'fks_saida' else 'ENTRADA')
                        obj['secoes'][field] = _section('EXECUTADA' if result else 'AUSENCIA_OBSERVADA', result)
                    except Exception:
                        obj['secoes'][field] = _section('INDISPONIVEL')
                else:
                    obj['secoes'][field] = _section(state)
        if any(o['identificacao'] != 'IDENTIFICADO' or any(s['estado'] not in ('EXECUTADA', 'AUSENCIA_OBSERVADA') for s in o['secoes'].values()) for o in report['objetos']):
            report['completude'] = 'INCOMPLETA'
        _reduce(report)
        validate(report)
        return report
    finally:
        cursor.close()


def validate(report):
    keys = {'versao', 'execucao', 'identidade', 'completude', 'visibilidade_catalogo', 'consistencia_transacional', 'correspondencia_semantica', 'objetos_solicitados', 'objetos_identificados', 'objetos', 'limites_atingidos'}
    if type(report) is not dict or set(report) != keys or type(report['versao']) is not int or report['versao'] != 1:
        raise ValueError('contrato invalido')
    if (report['execucao'] != 'CONCLUIDA' or report['identidade'] != 'CONFIRMADA'
        or report['visibilidade_catalogo'] != 'NAO_COMPROVADA' or report['consistencia_transacional'] != 'NAO_VERIFICADA'
        or report['correspondencia_semantica'] != 'INCONCLUSIVA' or report['completude'] not in ('SEM_TRUNCAMENTO_DETECTADO', 'INCOMPLETA')
        or type(report['objetos_solicitados']) is not int or report['objetos_solicitados'] != 4):
        raise ValueError('estado invalido')
    limits = report['limites_atingidos']
    if type(limits) is not list or any(type(x) is not str or x not in ('TABELAS', 'COLUNAS', 'PK', 'FK', 'SAIDA') for x in limits) or len(limits) != len(set(limits)):
        raise ValueError('limites invalidos')
    if type(report['objetos']) is not list or len(report['objetos']) != 4:
        raise ValueError('objetos invalidos')
    identified = 0
    incomplete = bool(limits)
    for obj, name in zip(report['objetos'], TABLES, strict=True):
        if type(obj) is not dict or set(obj) != {'nome', 'proprietario', 'tipo', 'identificacao', 'secoes'} or obj['nome'] != name or obj['proprietario'] != OWNER:
            raise ValueError('objeto invalido')
        state = obj['identificacao']
        if state not in ('IDENTIFICADO', 'AUSENTE_OU_INVISIVEL', 'INDISPONIVEL', 'TRUNCADA') or obj['tipo'] != ('TABLE' if state == 'IDENTIFICADO' else None):
            raise ValueError('identificacao invalida')
        identified += state == 'IDENTIFICADO'
        incomplete |= state != 'IDENTIFICADO'
        if state == 'TRUNCADA' and 'TABELAS' not in limits: raise ValueError('limite ausente')
        sections = obj['secoes']
        if type(sections) is not dict or set(sections) != set(SECTIONS): raise ValueError('secoes invalidas')
        fk_components = 0
        for field in SECTIONS:
            section = sections[field]
            if type(section) is not dict or set(section) != {'estado', 'linhas'}: raise ValueError('secao invalida')
            st, rows = section['estado'], section['linhas']
            if st not in ('EXECUTADA', 'AUSENCIA_OBSERVADA', 'INDISPONIVEL', 'TRUNCADA', 'NAO_EXECUTADA', 'OMITIDA_ORCAMENTO'):
                raise ValueError('estado invalido')
            if state != 'IDENTIFICADO' and st != 'NAO_EXECUTADA': raise ValueError('secao fora de escopo')
            if state == 'IDENTIFICADO' and st == 'NAO_EXECUTADA' and not (field == 'fks_entrada' and 'FK' in limits and sections['fks_saida']['estado'] == 'TRUNCADA'):
                raise ValueError('secao nao executada')
            if st in ('EXECUTADA', 'AUSENCIA_OBSERVADA'):
                if type(rows) is not list or (st == 'EXECUTADA') != bool(rows): raise ValueError('linhas invalidas')
            elif rows is not None: raise ValueError('linhas invalidas')
            if st not in ('EXECUTADA', 'AUSENCIA_OBSERVADA'): incomplete = True
            if st == 'TRUNCADA' and {'colunas':'COLUNAS', 'pk':'PK', 'fks_saida':'FK', 'fks_entrada':'FK'}[field] not in limits: raise ValueError('limite ausente')
            if st == 'OMITIDA_ORCAMENTO' and 'SAIDA' not in limits: raise ValueError('limite ausente')
            if rows is None: continue
            limit = {'colunas':MAX_COLUMNS, 'pk':MAX_PK, 'fks_saida':MAX_FK, 'fks_entrada':MAX_FK}[field]
            if len(rows) > limit: raise ValueError('limite excedido')
            if field == 'colunas':
                seen = set()
                for col in rows:
                    if type(col) is not dict or set(col) != {'nome','tipo','nulidade','ordinal'} or _identifier(col['nome']) != col['nome'] or _type_name(col['tipo']) != col['tipo'] or col['nome'] in seen or col['nulidade'] not in ('NAO_NULO','NULO_PERMITIDO','INDETERMINADA') or (col['ordinal'] is not None and (type(col['ordinal']) is not int or col['ordinal'] < 1)):
                        raise ValueError('coluna invalida')
                    seen.add(col['nome'])
            elif field == 'pk':
                if any(_identifier(x) != x for x in rows) or len(set(rows)) != len(rows): raise ValueError('pk invalida')
            else:
                if len({json.dumps(fk, sort_keys=True) for fk in rows}) != len(rows): raise ValueError('fk duplicada')
                for fk in rows:
                    if type(fk) is not dict or set(fk) != {'externa','objeto','componentes'} or type(fk['externa']) is not bool or type(fk['componentes']) is not list: raise ValueError('fk invalida')
                    if fk['externa']:
                        if fk['objeto'] is not None or fk['componentes']: raise ValueError('externa invalida')
                        fk_components += 1
                    elif _identifier(fk['objeto']) != fk['objeto'] or not fk['componentes'] or len(fk['componentes']) > MAX_FK: raise ValueError('fk invalida')
                    else:
                        fk_components += len(fk['componentes'])
                    for index, part in enumerate(fk['componentes'], 1):
                        if type(part) is not dict or set(part) != {'ordem','origem','destino'} or type(part['ordem']) is not int or part['ordem'] != index or _identifier(part['origem']) != part['origem'] or _identifier(part['destino']) != part['destino']: raise ValueError('componente invalido')
        if fk_components > MAX_FK: raise ValueError('fk excedida')
    if type(report['objetos_identificados']) is not int or report['objetos_identificados'] != identified or (report['completude'] == 'SEM_TRUNCAMENTO_DETECTADO') == incomplete or len(_encoded(report)) > MAX_BYTES:
        raise ValueError('total invalido')
