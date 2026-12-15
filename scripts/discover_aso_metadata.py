"""Descoberta limitada por metadados ODBC; sem leitura de dados funcionais."""
import json
import re

OWNER = 'bethadba'
TOKENS = ('ATESTAD', 'EXAME', 'SAUDE', 'OCUPAC', 'MEDIC', 'ASO', '2220', 'MONITOR')
EXACT = ('FOEMPREGADOS_ATESTADOS_OCUPACIONAIS', 'FOEMPREGADOS_ATESTADOS_OCUPACIONAIS_EXAMES')
MAX_DIRECT, MAX_RELATED, MAX_COLUMNS, MAX_PK, MAX_FK = 50, 30, 128, 32, 128
MAX_BYTES = 112 * 1024

# Inventário independente: cada chamada examina no máximo 500 linhas e
# observa uma linha adicional para detectar truncamento (20 * 501 = 10020).
INVENTORY_MAX_OBJECTS = 500
INVENTORY_MAX_CALL_ROWS = 500
INVENTORY_MAX_TOTAL_ROWS = 10020
INVENTORY_SEARCHES = tuple((f'EXATO_{i+1}_{case}', name if case == 'MAIUSCULO' else name.lower(), name)
                           for i, name in enumerate(EXACT) for case in ('MAIUSCULO', 'MINUSCULO')) + tuple(
    (f'{token}_{case}', '%' + (token if case == 'MAIUSCULO' else token.lower()) + '%', token)
    for token in TOKENS for case in ('MAIUSCULO', 'MINUSCULO'))


def _inventory_size(report):
    return len((json.dumps(report, ensure_ascii=True, sort_keys=True) + '\r\n').encode('utf-8'))


def _inventory_fit(report):
    if _inventory_size(report) <= MAX_BYTES:
        return
    if 'SAIDA' not in report['limites_atingidos']:
        report['limites_atingidos'].append('SAIDA')
    report['completude'] = 'INCOMPLETA'
    while report['objetos'] and _inventory_size(report) > MAX_BYTES:
        report['objetos'].pop()
        report['quantidade_retornada'] -= 1
    if _inventory_size(report) > MAX_BYTES:
        raise ValueError('envelope excede limite')


def collect_inventory(connection):
    report = {'versao': 1, 'execucao': 'CONCLUIDA', 'identidade': 'CONFIRMADA',
              'descoberta': 'SEM_CANDIDATOS', 'completude': 'SEM_TRUNCAMENTO_DETECTADO',
              'visibilidade_catalogo': 'NAO_COMPROVADA', 'consistencia_transacional': 'NAO_VERIFICADA',
              'correspondencia_semantica': 'INCONCLUSIVA', 'quantidade_retornada': 0,
              'quantidade_observada_limitada': 0, 'quantidade_total': 'DESCONHECIDA',
              'linhas_examinadas': 0, 'objetos': [], 'limites_atingidos': [],
              'buscas': [{'busca': label, 'estado': 'NAO_EXECUTADA'} for label, _, _ in INVENTORY_SEARCHES]}
    objects = {}
    cursor = connection.cursor()
    try:
        for search, (label, pattern, target) in zip(report['buscas'], INVENTORY_SEARCHES, strict=True):
            remaining = INVENTORY_MAX_TOTAL_ROWS - report['linhas_examinadas']
            if remaining <= 0:
                if 'LINHAS_TOTAIS' not in report['limites_atingidos']:
                    report['limites_atingidos'].append('LINHAS_TOTAIS')
                continue
            try:
                rows = cursor.tables(table=pattern, schema=OWNER).fetchmany(min(INVENTORY_MAX_CALL_ROWS + 1, remaining))
            except Exception:
                search['estado'] = 'INDISPONIVEL'
                continue
            report['linhas_examinadas'] += len(rows)
            search['estado'] = 'TRUNCADA' if len(rows) > INVENTORY_MAX_CALL_ROWS or (len(rows) == remaining and remaining <= INVENTORY_MAX_CALL_ROWS) else 'EXECUTADA'
            if search['estado'] == 'TRUNCADA':
                marker = 'LINHAS_POR_BUSCA' if len(rows) > INVENTORY_MAX_CALL_ROWS else 'LINHAS_TOTAIS'
                if marker not in report['limites_atingidos']:
                    report['limites_atingidos'].append(marker)
            for row in rows[:INVENTORY_MAX_CALL_ROWS]:
                if len(row) < 4 or not isinstance(row[1], str) or row[1].casefold() != OWNER:
                    continue
                try:
                    name = _identifier(row[2])
                except ValueError:
                    search['estado'] = 'INDISPONIVEL'
                    continue
                kind = row[3].upper() if type(row[3]) is str else ''
                if kind not in ('TABLE', 'VIEW'):
                    continue
                is_exact = label.startswith('EXATO_')
                if (is_exact and name != target) or (not is_exact and target not in name):
                    continue
                if name not in objects:
                    if len(objects) >= INVENTORY_MAX_OBJECTS:
                        if 'OBJETOS' not in report['limites_atingidos']:
                            report['limites_atingidos'].append('OBJETOS')
                        # Preserve an exact-name candidate even when it is
                        # first observed in a later broad search.
                        replaceable = [item for item in objects if item not in EXACT]
                        if name not in EXACT or not replaceable:
                            continue
                        del objects[max(replaceable)]
                    objects[name] = {'nome': name, 'proprietario': OWNER, 'tipo': kind, 'criterios': []}
                if objects[name]['tipo'] != kind:
                    search['estado'] = 'INDISPONIVEL'
                    continue
                criterion = 'NOME_EXATO' if is_exact else target
                if criterion not in objects[name]['criterios']:
                    objects[name]['criterios'].append(criterion)
        report['objetos'] = sorted(objects.values(), key=lambda o: (o['nome'] not in EXACT, o['nome']))
        report['quantidade_observada_limitada'] = len(objects)
        report['quantidade_retornada'] = len(objects)
        report['descoberta'] = 'CANDIDATOS_ENCONTRADOS' if objects else 'SEM_CANDIDATOS'
        if report['limites_atingidos'] or any(s['estado'] != 'EXECUTADA' for s in report['buscas']):
            report['completude'] = 'INCOMPLETA'
        _inventory_fit(report)
        validate_inventory(report)
        return report
    finally:
        cursor.close()


def validate_inventory(report):
    keys = {'versao', 'execucao', 'identidade', 'descoberta', 'completude', 'visibilidade_catalogo',
            'consistencia_transacional', 'correspondencia_semantica', 'quantidade_retornada',
            'quantidade_observada_limitada', 'quantidade_total', 'linhas_examinadas', 'objetos', 'limites_atingidos', 'buscas'}
    if type(report) is not dict or set(report) != keys:
        raise ValueError('contrato invalido')
    if (type(report['versao']) is not int or report['versao'] != 1 or report['execucao'] != 'CONCLUIDA'
        or report['identidade'] != 'CONFIRMADA' or report['visibilidade_catalogo'] != 'NAO_COMPROVADA'
        or report['consistencia_transacional'] != 'NAO_VERIFICADA' or report['correspondencia_semantica'] != 'INCONCLUSIVA'
        or report['quantidade_total'] != 'DESCONHECIDA' or report['completude'] not in ('INCOMPLETA', 'SEM_TRUNCAMENTO_DETECTADO')):
        raise ValueError('estado invalido')
    for field, maximum in (('quantidade_retornada', INVENTORY_MAX_OBJECTS), ('quantidade_observada_limitada', INVENTORY_MAX_OBJECTS), ('linhas_examinadas', INVENTORY_MAX_TOTAL_ROWS)):
        if type(report[field]) is not int or not 0 <= report[field] <= maximum:
            raise ValueError('contador invalido')
    if type(report['buscas']) is not list or len(report['buscas']) != len(INVENTORY_SEARCHES):
        raise ValueError('buscas invalidas')
    for item, (label, _, _) in zip(report['buscas'], INVENTORY_SEARCHES, strict=True):
        if type(item) is not dict or set(item) != {'busca', 'estado'} or item['busca'] != label or item['estado'] not in ('EXECUTADA', 'TRUNCADA', 'INDISPONIVEL', 'NAO_EXECUTADA'):
            raise ValueError('busca invalida')
    limits = report['limites_atingidos']
    if type(limits) is not list or any(type(x) is not str or x not in ('LINHAS_POR_BUSCA', 'LINHAS_TOTAIS', 'OBJETOS', 'SAIDA') for x in limits) or len(limits) != len(set(limits)):
        raise ValueError('limites invalidos')
    if (limits or any(x['estado'] != 'EXECUTADA' for x in report['buscas'])) and report['completude'] != 'INCOMPLETA':
        raise ValueError('completude invalida')
    if any(x['estado'] == 'TRUNCADA' for x in report['buscas']) and not ({'LINHAS_POR_BUSCA', 'LINHAS_TOTAIS'} & set(limits)):
        raise ValueError('truncamento nao sinalizado')
    if any(x['estado'] == 'NAO_EXECUTADA' for x in report['buscas']) and 'LINHAS_TOTAIS' not in limits:
        raise ValueError('busca nao executada sem limite')
    objects = report['objetos']
    if type(objects) is not list or len(objects) != report['quantidade_retornada'] or len(objects) > report['quantidade_observada_limitada']:
        raise ValueError('contagem invalida')
    if report['quantidade_observada_limitada'] > report['linhas_examinadas']:
        raise ValueError('contagem impossivel')
    if report['quantidade_retornada'] < report['quantidade_observada_limitada'] and 'SAIDA' not in limits:
        raise ValueError('truncamento nao sinalizado')
    if report['descoberta'] != ('CANDIDATOS_ENCONTRADOS' if report['quantidade_observada_limitada'] else 'SEM_CANDIDATOS'):
        raise ValueError('descoberta invalida')
    seen = set()
    for obj in objects:
        if type(obj) is not dict or set(obj) != {'nome', 'proprietario', 'tipo', 'criterios'}:
            raise ValueError('objeto invalido')
        name = _identifier(obj['nome'])
        if name != obj['nome'] or name in seen or obj['proprietario'] != OWNER or obj['tipo'] not in ('TABLE', 'VIEW'):
            raise ValueError('objeto invalido')
        seen.add(name)
        criteria = obj['criterios']
        if type(criteria) is not list or not criteria or any(type(x) is not str or x not in (*TOKENS, 'NOME_EXATO') for x in criteria) or len(criteria) != len(set(criteria)):
            raise ValueError('criterios invalidos')
        if any((c == 'NOME_EXATO' and name not in EXACT) or (c != 'NOME_EXATO' and c not in name) for c in criteria):
            raise ValueError('criterios divergentes')
    if objects != sorted(objects, key=lambda o: (o['nome'] not in EXACT, o['nome'])) or _inventory_size(report) > MAX_BYTES:
        raise ValueError('saida invalida')


def _identifier(value):
    if type(value) is not str or re.fullmatch(r'[A-Za-z0-9_]{1,128}', value, flags=re.ASCII) is None:
        raise ValueError('identificador indisponivel')
    return value.upper()


def _rows(cursor, limit):
    rows = cursor.fetchmany(limit + 1)
    if len(rows) > limit:
        raise OverflowError('limite')
    return rows


def _encoded(report):
    # Windows text stdout may translate the final newline to CRLF. Count both
    # bytes, conservatively also on platforms that emit only LF.
    return (json.dumps(report, ensure_ascii=True, sort_keys=True) + '\r\n').encode('utf-8')


def _empty():
    return {'versao': 1, 'execucao': 'CONCLUIDA', 'identidade': 'CONFIRMADA',
            'descoberta': 'SEM_CANDIDATOS', 'completude': 'SEM_TRUNCAMENTO_DETECTADO',
            'visibilidade_catalogo': 'NAO_COMPROVADA', 'consistencia_transacional': 'NAO_VERIFICADA',
            'correspondencia_semantica': 'INCONCLUSIVA', 'objetos': [], 'limites_atingidos': []}


def _record_limit(report, label):
    if label not in report['limites_atingidos']:
        report['limites_atingidos'].append(label)
    report['completude'] = 'INCOMPLETA'


def _fit(report):
    if len(_encoded(report)) > MAX_BYTES:
        report['objetos'] = []
        _record_limit(report, 'SAIDA')
    return report


def _catalog(cursor, operation, limit, report, label, **kwargs):
    try:
        return _rows(getattr(cursor, operation)(**kwargs), limit)
    except OverflowError:
        _record_limit(report, label)
        return None
    except Exception:
        report['completude'] = 'INCOMPLETA'
        return None


def collect(connection):
    report = _empty()
    cursor = connection.cursor()
    direct, related = {}, {}
    try:
        for token in TOKENS:
            # Tokens contain no ODBC wildcard characters. Results are filtered
            # again locally, so driver case/pattern semantics cannot widen scope.
            for case in (token, token.lower()):
                rows = _catalog(cursor, 'tables', MAX_DIRECT, report, 'OBJETOS_DIRETOS',
                                table='%' + case + '%', schema=OWNER)
                if rows is None:
                    continue
                for row in rows:
                    if not isinstance(row[1], str) or row[1].casefold() != OWNER:
                        continue
                    try:
                        name = _identifier(row[2])
                    except ValueError:
                        report['completude'] = 'INCOMPLETA'
                        continue
                    kind = str(row[3]).upper() if row[3] is not None else ''
                    if kind not in ('TABLE', 'VIEW') or token not in name:
                        continue
                    if name not in direct and len(direct) >= MAX_DIRECT:
                        _record_limit(report, 'OBJETOS_DIRETOS')
                        continue
                    if name in direct and direct[name]['tipo'] != kind:
                        report['completude'] = 'INCOMPLETA'
                        continue
                    entry = direct.setdefault(name, {'nome': name, 'proprietario': OWNER, 'tipo': kind,
                                                     'origem': 'DIRETO', 'criterios': [], 'colunas': None,
                                                     'pk': None, 'fks': None})
                    if token not in entry['criterios']:
                        entry['criterios'].append(token)
                    if name in EXACT and 'NOME_EXATO' not in entry['criterios']:
                        entry['criterios'].append('NOME_EXATO')
        report['descoberta'] = 'CANDIDATOS_ENCONTRADOS' if direct else 'SEM_CANDIDATOS'
        # FK calls are performed in each direction separately. Only direct
        # objects drive expansion; related objects never trigger expansion.
        queue = list(direct)
        position = 0
        while position < len(queue):
            name = queue[position]
            position += 1
            entry = direct.get(name) or related[name]
            if entry['origem'] == 'RELACIONADO':
                found = _catalog(cursor, 'tables', MAX_RELATED, report, 'OBJETOS_RELACIONADOS', table=name, schema=OWNER)
                if found is not None:
                    matches = [r for r in found if isinstance(r[1], str) and r[1].casefold() == OWNER and isinstance(r[2], str) and r[2].upper() == name and str(r[3]).upper() in ('TABLE', 'VIEW')]
                    if len(matches) == 1:
                        entry['tipo'] = str(matches[0][3]).upper()
                    else:
                        report['completude'] = 'INCOMPLETA'
            columns = _catalog(cursor, 'columns', MAX_COLUMNS, report, 'COLUNAS', table=name, schema=OWNER)
            if columns is not None:
                try:
                    entry['colunas'] = [{'nome': _identifier(r[3]), 'tipo': _identifier(r[5]),
                        'nulidade': {0: 'NAO_NULO', 1: 'NULO_PERMITIDO'}.get(r[10], 'INDETERMINADA') if type(r[10]) is int else 'INDETERMINADA',
                        'ordinal': r[16] if len(r) > 16 and type(r[16]) is int and r[16] > 0 else None}
                        for r in columns if isinstance(r[1], str) and r[1].casefold() == OWNER and isinstance(r[2], str) and r[2].upper() == name]
                except Exception:
                    entry['colunas'] = None
                    report['completude'] = 'INCOMPLETA'
            pks = _catalog(cursor, 'primaryKeys', MAX_PK, report, 'PK', table=name, schema=OWNER)
            if pks is not None:
                try:
                    parts = [(r[4], _identifier(r[3])) for r in pks if isinstance(r[1], str) and r[1].casefold() == OWNER and isinstance(r[2], str) and r[2].upper() == name]
                    if any(type(n) is not int for n, _ in parts) or sorted(n for n, _ in parts) != list(range(1, len(parts)+1)):
                        raise ValueError('ordem invalida')
                    entry['pk'] = [column for _, column in sorted(parts)]
                except Exception:
                    report['completude'] = 'INCOMPLETA'
            fks = []
            complete = True
            fk_row_count = 0
            for direction, args in (('SAIDA', {'foreignTable': name, 'foreignSchema': OWNER}),
                                    ('ENTRADA', {'table': name, 'schema': OWNER})):
                rows = _catalog(cursor, 'foreignKeys', MAX_FK, report, 'FK', **args)
                if rows is None:
                    complete = False
                    continue
                fk_row_count += len(rows)
                if fk_row_count > MAX_FK:
                    _record_limit(report, 'FK')
                    complete = False
                    continue
                groups = {}
                try:
                    for r in rows:
                        if direction == 'SAIDA' and (str(r[5]).casefold() != OWNER or str(r[6]).upper() != name):
                            continue
                        if direction == 'ENTRADA' and (str(r[1]).casefold() != OWNER or str(r[2]).upper() != name):
                            continue
                        if not isinstance(r[1], str) or not r[1] or not isinstance(r[5], str) or not r[5]:
                            raise ValueError('proprietario indisponivel')
                        external = r[1].casefold() != OWNER or r[5].casefold() != OWNER
                        if external:
                            fks.append({'direcao': direction, 'externa': True, 'objeto': None, 'componentes': []})
                            continue
                        other = _identifier(r[2] if direction == 'SAIDA' else r[6])
                        fkname = _identifier(r[11])
                        seq = r[8]
                        if type(seq) is not int or seq < 1:
                            raise ValueError('ordem invalida')
                        groups.setdefault((other, fkname), []).append((seq, _identifier(r[7]), _identifier(r[3])))
                    for (other, _), parts in groups.items():
                        if sorted(x[0] for x in parts) != list(range(1, len(parts)+1)):
                            raise ValueError('ordem invalida')
                        fks.append({'direcao': direction, 'externa': False, 'objeto': other,
                                    'componentes': [{'ordem': n, 'origem': fk, 'destino': pk} for n, fk, pk in sorted(parts)]})
                        if entry['origem'] == 'DIRETO' and other not in direct and other not in related:
                            if len(related) >= MAX_RELATED:
                                _record_limit(report, 'OBJETOS_RELACIONADOS')
                            else:
                                related[other] = {'nome': other, 'proprietario': OWNER, 'tipo': 'INDETERMINADO',
                                                  'origem': 'RELACIONADO', 'criterios': [], 'colunas': None, 'pk': None, 'fks': None}
                                queue.append(other)
                except Exception:
                    complete = False
                    report['completude'] = 'INCOMPLETA'
            entry['fks'] = fks if complete else None
        report['objetos'] = list(direct.values()) + list(related.values())
        _fit(report)
        validate(report)
        return report
    finally:
        cursor.close()


def validate(report):
    if type(report) is not dict or set(report) != set(_empty()):
        raise ValueError('contrato invalido')
    for key in ('versao', 'execucao', 'identidade', 'visibilidade_catalogo', 'consistencia_transacional', 'correspondencia_semantica'):
        if type(report[key]) is not type(_empty()[key]) or report[key] != _empty()[key]:
            raise ValueError('estado invalido')
    if report['descoberta'] not in ('SEM_CANDIDATOS', 'CANDIDATOS_ENCONTRADOS') or report['completude'] not in ('INCOMPLETA', 'SEM_TRUNCAMENTO_DETECTADO'):
        raise ValueError('estado invalido')
    if type(report['limites_atingidos']) is not list or len(set(report['limites_atingidos'])) != len(report['limites_atingidos']) or any(x not in ('OBJETOS_DIRETOS', 'OBJETOS_RELACIONADOS', 'COLUNAS', 'PK', 'FK', 'SAIDA') for x in report['limites_atingidos']):
        raise ValueError('limite invalido')
    if report['limites_atingidos'] and report['completude'] != 'INCOMPLETA':
        raise ValueError('completude invalida')
    if type(report['objetos']) is not list or len(report['objetos']) > MAX_DIRECT + MAX_RELATED:
        raise ValueError('objetos invalidos')
    direct_count = sum(type(o) is dict and o.get('origem') == 'DIRETO' for o in report['objetos'])
    related_count = sum(type(o) is dict and o.get('origem') == 'RELACIONADO' for o in report['objetos'])
    if direct_count > MAX_DIRECT or related_count > MAX_RELATED:
        raise ValueError('objetos excedidos')
    if report['descoberta'] == 'SEM_CANDIDATOS' and direct_count:
        raise ValueError('descoberta invalida')
    if report['descoberta'] == 'CANDIDATOS_ENCONTRADOS' and not direct_count and 'SAIDA' not in report['limites_atingidos']:
        raise ValueError('descoberta invalida')
    names = set()
    for obj in report['objetos']:
        if type(obj) is not dict or set(obj) != {'nome', 'proprietario', 'tipo', 'origem', 'criterios', 'colunas', 'pk', 'fks'}:
            raise ValueError('objeto invalido')
        if _identifier(obj['nome']) != obj['nome'] or obj['nome'] in names or obj['proprietario'] != OWNER or obj['tipo'] not in ('TABLE', 'VIEW', 'INDETERMINADO') or obj['origem'] not in ('DIRETO', 'RELACIONADO'):
            raise ValueError('objeto invalido')
        names.add(obj['nome'])
        if type(obj['criterios']) is not list or len(set(obj['criterios'])) != len(obj['criterios']) or any(x not in (*TOKENS, 'NOME_EXATO') for x in obj['criterios']):
            raise ValueError('criterios invalidos')
        if obj['origem'] == 'DIRETO' and (not obj['criterios'] or obj['tipo'] == 'INDETERMINADO'):
            raise ValueError('candidato invalido')
        if any(token != 'NOME_EXATO' and token not in obj['nome'] for token in obj['criterios']):
            raise ValueError('criterio divergente')
        if 'NOME_EXATO' in obj['criterios'] and obj['nome'] not in EXACT:
            raise ValueError('nome exato divergente')
        if obj['origem'] == 'RELACIONADO' and obj['criterios']:
            raise ValueError('relacionado invalido')
        if report['completude'] == 'SEM_TRUNCAMENTO_DETECTADO' and (obj['tipo'] == 'INDETERMINADO' or any(obj[x] is None for x in ('colunas', 'pk', 'fks'))):
            raise ValueError('metadados incompletos')
        for field, limit in (('colunas', MAX_COLUMNS), ('pk', MAX_PK), ('fks', MAX_FK)):
            if obj[field] is not None and (type(obj[field]) is not list or len(obj[field]) > limit):
                raise ValueError('metadados invalidos')
        for column in obj['colunas'] or []:
            if type(column) is not dict or set(column) != {'nome', 'tipo', 'nulidade', 'ordinal'} or _identifier(column['nome']) != column['nome'] or _identifier(column['tipo']) != column['tipo'] or column['nulidade'] not in ('NAO_NULO', 'NULO_PERMITIDO', 'INDETERMINADA') or (column['ordinal'] is not None and (type(column['ordinal']) is not int or column['ordinal'] < 1)):
                raise ValueError('coluna invalida')
        if obj['colunas'] is not None and len({c['nome'] for c in obj['colunas']}) != len(obj['colunas']):
            raise ValueError('coluna duplicada')
        for col in obj['pk'] or []:
            if _identifier(col) != col: raise ValueError('pk invalida')
        if obj['pk'] is not None and len(set(obj['pk'])) != len(obj['pk']):
            raise ValueError('pk duplicada')
        for fk in obj['fks'] or []:
            if type(fk) is not dict or set(fk) != {'direcao', 'externa', 'objeto', 'componentes'} or fk['direcao'] not in ('SAIDA', 'ENTRADA') or type(fk['externa']) is not bool or type(fk['componentes']) is not list:
                raise ValueError('fk invalida')
            if fk['externa']:
                if fk['objeto'] is not None or fk['componentes']: raise ValueError('fk externa invalida')
            else:
                if _identifier(fk['objeto']) != fk['objeto'] or not fk['componentes'] or len(fk['componentes']) > MAX_FK:
                    raise ValueError('fk invalida')
            for i, part in enumerate(fk['componentes'], 1):
                if type(part) is not dict or set(part) != {'ordem', 'origem', 'destino'} or type(part['ordem']) is not int or part['ordem'] != i or _identifier(part['origem']) != part['origem'] or _identifier(part['destino']) != part['destino']:
                    raise ValueError('componente invalido')
    if len(_encoded(report)) > MAX_BYTES:
        raise ValueError('saida excedida')
