import importlib.util
import json
import io
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from test_verify_sqlanywhere17_metadata import Connection, module as verifier

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / (name + '.py'))
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


discovery = load('discover_aso_metadata')
supervisor = load('supervise_sqlanywhere17_metadata')


class Cursor:
    def __init__(self):
        self.rows = []
        self.closed = False
        self.calls = []

    def tables(self, **kwargs):
        self.calls.append(('tables', kwargs))
        assert kwargs['schema'] == 'bethadba'
        pattern = kwargs['table'].upper()
        self.rows = []
        for name, typ in [('FO_EXAME', 'TABLE'), ('VW_SAUDE', 'VIEW'), ('EMPREGADO', 'TABLE')]:
            if pattern.strip('%') in name:
                self.rows.append((None, 'bethadba', name, typ))
        return self

    def columns(self, **kwargs):
        self.calls.append(('columns', kwargs))
        r = [None] * 18
        r[1:4] = ['bethadba', kwargs['table'], 'ID']
        r[5], r[10], r[16] = 'INTEGER', 0, 1
        self.rows = [r]
        return self

    def primaryKeys(self, **kwargs):
        self.calls.append(('primaryKeys', kwargs))
        self.rows = [(None, 'bethadba', kwargs['table'], 'ID', 1, None)] if kwargs['table'] != 'VW_SAUDE' else []
        return self

    def foreignKeys(self, **kwargs):
        self.calls.append(('foreignKeys', kwargs))
        self.rows = []
        if kwargs.get('foreignTable') == 'FO_EXAME' or kwargs.get('table') == 'EMPREGADO':
            self.rows = [(None, 'bethadba', 'EMPREGADO', 'ID', None, 'bethadba', 'FO_EXAME', 'ID', 1, None, None, 'FK_EXAME', None, None)]
        return self

    def fetchmany(self, size):
        return self.rows[:size]

    def close(self):
        self.closed = True


def test_discovers_table_view_and_one_hop_fk():
    cursor = Cursor()
    result = discovery.collect(SimpleNamespace(cursor=lambda: cursor))
    assert result['descoberta'] == 'CANDIDATOS_ENCONTRADOS'
    byname = {o['nome']: o for o in result['objetos']}
    assert set(byname) == {'FO_EXAME', 'VW_SAUDE', 'EMPREGADO'}
    assert byname['VW_SAUDE']['tipo'] == 'VIEW' and byname['VW_SAUDE']['pk'] == []
    assert byname['FO_EXAME']['fks'][0]['direcao'] == 'SAIDA'
    assert byname['EMPREGADO']['fks'][0]['direcao'] == 'ENTRADA'
    assert byname['EMPREGADO']['origem'] == 'RELACIONADO'
    assert cursor.closed
    assert all(name in {'tables', 'columns', 'primaryKeys', 'foreignKeys'} for name, _ in cursor.calls)
    discovery.validate(result)


def test_empty_is_not_proof_of_absence():
    cursor = Cursor()
    cursor.tables = lambda **_: setattr(cursor, 'rows', []) or cursor
    result = discovery.collect(SimpleNamespace(cursor=lambda: cursor))
    assert result['descoberta'] == 'SEM_CANDIDATOS'
    assert result['visibilidade_catalogo'] == 'NAO_COMPROVADA'


def test_catalog_error_is_incomplete():
    cursor = Cursor()
    cursor.columns = Mock(side_effect=RuntimeError('segredo'))
    result = discovery.collect(SimpleNamespace(cursor=lambda: cursor))
    assert result['completude'] == 'INCOMPLETA'
    assert 'segredo' not in json.dumps(result)


@pytest.mark.parametrize('field,value', [('extra', 1), ('correspondencia_semantica', 'CONFIRMADA'), ('consistencia_transacional', 'CONFIRMADA'), ('versao', True)])
def test_contract_rejects_invalid_fields(field, value):
    report = discovery._empty()
    report[field] = value
    with pytest.raises(ValueError):
        discovery.validate(report)


def test_budget_includes_newline_and_utf8():
    report = discovery._empty()
    raw = discovery._encoded(report)
    assert raw.endswith(b'\n') and len(raw) <= 112 * 1024 < supervisor.MAX_OUTPUT


def test_parent_rejects_arguments_before_prompt(monkeypatch):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    prompt = Mock()
    monkeypatch.setattr(supervisor.getpass, 'getpass', prompt)
    assert supervisor.main(['--execucao-autorizada', '--modo', 'descobrir-metadados-aso', '--empresa', '6']) == 2
    prompt.assert_not_called()


@pytest.mark.parametrize('operation,label,limit', [
    ('tables', 'OBJETOS_DIRETOS', discovery.MAX_DIRECT),
    ('columns', 'COLUNAS', discovery.MAX_COLUMNS),
    ('primaryKeys', 'PK', discovery.MAX_PK),
    ('foreignKeys', 'FK', discovery.MAX_FK),
])
def test_each_metadata_limit_is_explicit(operation, label, limit):
    cursor = Cursor()
    original = getattr(cursor, operation)
    def oversized(**kwargs):
        original(**kwargs)
        cursor.rows = [None] * (limit + 1)
        return cursor
    setattr(cursor, operation, oversized)
    result = discovery.collect(SimpleNamespace(cursor=lambda: cursor))
    assert label in result['limites_atingidos']
    assert result['completude'] == 'INCOMPLETA'


@pytest.mark.parametrize('offset', [-1, 0, 1])
def test_serialization_budget_boundary(monkeypatch, offset):
    report = discovery._empty()
    report['descoberta'] = 'CANDIDATOS_ENCONTRADOS'
    report['objetos'] = [{'nome':'FO_EXAME', 'proprietario':'bethadba', 'tipo':'TABLE',
                          'origem':'DIRETO', 'criterios':['EXAME'], 'colunas':[], 'pk':[], 'fks':[]}]
    initial = len(discovery._encoded(report))
    monkeypatch.setattr(discovery, 'MAX_BYTES', initial + offset)
    result = discovery._fit(report)
    if offset < 0:
        assert 'SAIDA' in result['limites_atingidos']
        assert result['objetos'] == [] and len(discovery._encoded(result)) <= discovery.MAX_BYTES
    else:
        assert result['limites_atingidos'] == []
    discovery.validate(result)


def test_fk_composite_order_and_external_scope():
    cursor = Cursor()
    original = cursor.foreignKeys
    def fks(**kwargs):
        original(**kwargs)
        if kwargs.get('foreignTable') == 'FO_EXAME':
            cursor.rows = [
                (None, 'bethadba', 'EMPREGADO', 'B', None, 'bethadba', 'FO_EXAME', 'Y', 2, None, None, 'FK_EXAME', None, None),
                (None, 'bethadba', 'EMPREGADO', 'A', None, 'bethadba', 'FO_EXAME', 'X', 1, None, None, 'FK_EXAME', None, None),
                (None, 'EXTERNO', 'SEGREDO', 'C', None, 'bethadba', 'FO_EXAME', 'Z', 1, None, None, 'OUTRA', None, None)]
        return cursor
    cursor.foreignKeys = fks
    report = discovery.collect(SimpleNamespace(cursor=lambda: cursor))
    fks = next(x for x in report['objetos'] if x['nome'] == 'FO_EXAME')['fks']
    assert next(f for f in fks if not f['externa'])['componentes'] == [
        {'ordem':1, 'origem':'X', 'destino':'A'}, {'ordem':2, 'origem':'Y', 'destino':'B'}]
    assert 'SEGREDO' not in json.dumps(report)


def test_parent_accepts_valid_output_and_rejects_extra(monkeypatch, capsys):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda _: 'credencial_sintetica')
    report = discovery._empty()
    runner = Mock(return_value={'motivo':'concluido', 'exit_code':0, 'output':json.dumps(report).encode()})
    monkeypatch.setattr(supervisor, 'supervise', runner)
    args = ['--execucao-autorizada', '--modo', 'descobrir-metadados-aso']
    assert supervisor.main(args) == 0
    assert 'credencial_sintetica' not in capsys.readouterr().out
    report['extra'] = 'segredo_sintetico'
    runner.return_value['output'] = json.dumps(report).encode()
    assert supervisor.main(args) == 2
    assert 'segredo_sintetico' not in capsys.readouterr().out


def test_worker_identity_failure_rolls_back_and_no_catalog(monkeypatch, capsys):
    connection = Connection()
    connection.identity = ('outro', 'db', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    payload = {'mode':'descobrir-metadados-aso', 'server':'engine', 'database':'db', 'file_identity':r'C:\dados\base.db', 'uid':'EXTERNO', 'pwd':'credencial_sintetica'}
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=lambda *_a, **_k: connection))
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: verifier)
    collector = Mock(wraps=discovery.collect)
    monkeypatch.setattr(supervisor, '_load_aso_discovery', lambda: SimpleNamespace(collect=collector, validate=discovery.validate))
    assert supervisor._worker() == 2
    collector.assert_not_called()
    assert connection.rolled_back and connection.closed
    assert 'credencial_sintetica' not in capsys.readouterr().out


def test_direct_duplicates_across_patterns_and_exact_name():
    cursor = Cursor()
    def tables(**kwargs):
        cursor.rows = [(None, 'bethadba', discovery.EXACT[0], 'TABLE'),
                       (None, 'OUTRO', 'FO_EXAME_PRIVADO', 'TABLE')]
        return cursor
    cursor.tables = tables
    cursor.foreignKeys = lambda **_: setattr(cursor, 'rows', []) or cursor
    report = discovery.collect(SimpleNamespace(cursor=lambda: cursor))
    assert len(report['objetos']) == 1
    assert 'NOME_EXATO' in report['objetos'][0]['criterios']
    assert 'FO_EXAME_PRIVADO' not in json.dumps(report)


def test_related_limit_and_no_second_hop():
    cursor = Cursor()
    def fks(**kwargs):
        cursor.calls.append(('foreignKeys', kwargs))
        cursor.rows = []
        if kwargs.get('foreignTable') == 'FO_EXAME':
            cursor.rows = [(None, 'bethadba', f'REL_{i}', 'ID', None, 'bethadba', 'FO_EXAME', 'ID', 1, None, None, f'FK_{i}', None, None) for i in range(32)]
        elif kwargs.get('foreignTable', '').startswith('REL_'):
            cursor.rows = [(None, 'bethadba', 'SEGUNDO_NIVEL', 'ID', None, 'bethadba', kwargs['foreignTable'], 'ID', 1, None, None, 'FK_NEXT', None, None)]
        return cursor
    cursor.foreignKeys = fks
    report = discovery.collect(SimpleNamespace(cursor=lambda: cursor))
    assert 'OBJETOS_RELACIONADOS' in report['limites_atingidos']
    assert sum(o['origem'] == 'RELACIONADO' for o in report['objetos']) == 30
    assert all(o['nome'] != 'SEGUNDO_NIVEL' for o in report['objetos'])


def test_composite_primary_key_preserves_sequence():
    cursor = Cursor()
    def primaryKeys(**kwargs):
        cursor.rows = [(None, 'bethadba', kwargs['table'], 'B', 2, None),
                       (None, 'bethadba', kwargs['table'], 'A', 1, None)]
        return cursor
    cursor.primaryKeys = primaryKeys
    report = discovery.collect(SimpleNamespace(cursor=lambda: cursor))
    assert all(o['pk'] == ['A', 'B'] for o in report['objetos'])


def test_cycle_does_not_expand_recursively():
    cursor = Cursor()
    def fks(**kwargs):
        cursor.rows = []
        if kwargs.get('foreignTable') == 'FO_EXAME':
            cursor.rows = [(None, 'bethadba', 'EMPREGADO', 'ID', None, 'bethadba', 'FO_EXAME', 'ID', 1, None, None, 'FK_1', None, None)]
        elif kwargs.get('foreignTable') == 'EMPREGADO':
            cursor.rows = [(None, 'bethadba', 'FO_EXAME', 'ID', None, 'bethadba', 'EMPREGADO', 'ID', 1, None, None, 'FK_2', None, None)]
        return cursor
    cursor.foreignKeys = fks
    report = discovery.collect(SimpleNamespace(cursor=lambda: cursor))
    assert [x['nome'] for x in report['objetos']].count('EMPREGADO') == 1
    assert len(report['objetos']) == 3


def test_duplicate_objects_are_rejected():
    cursor = Cursor()
    report = discovery.collect(SimpleNamespace(cursor=lambda: cursor))
    report['objetos'].append(report['objetos'][0])
    with pytest.raises(ValueError):
        discovery.validate(report)


@pytest.mark.parametrize('scenario', ['success', 'protocol', 'connect', 'query', 'rollback', 'close'])
def test_worker_new_mode_guards_cleanup_and_sanitizes(monkeypatch, capsys, scenario):
    connection = Connection()
    connection.identity = ('engine', 'db', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    if scenario == 'protocol':
        connection.identity = ('engine', 'db', r'C:\dados\base.db', 'EXTERNO', 'TCPIP')
    collector = Mock(return_value=discovery._empty())
    if scenario == 'query': collector.side_effect = RuntimeError('driver_sintetico')
    calls = []
    def rollback():
        calls.append('rollback')
        if scenario == 'rollback': raise RuntimeError('driver_sintetico')
    def close():
        calls.append('close')
        if scenario == 'close': raise RuntimeError('driver_sintetico')
    connection.rollback, connection.close = rollback, close
    def connect(*_args, **_kwargs):
        if scenario == 'connect': raise RuntimeError('driver_sintetico')
        return connection
    payload = {'mode':'descobrir-metadados-aso', 'server':'engine', 'database':'db',
               'file_identity':r'C:\dados\base.db', 'uid':'EXTERNO', 'pwd':'credencial_sintetica'}
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=connect))
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: verifier)
    monkeypatch.setattr(supervisor, '_load_aso_discovery', lambda: SimpleNamespace(collect=collector, validate=discovery.validate))
    assert supervisor._worker() == (0 if scenario == 'success' else 2)
    out = capsys.readouterr()
    assert 'credencial_sintetica' not in out.out + out.err and 'driver_sintetico' not in out.out + out.err
    if scenario != 'connect': assert calls == ['rollback', 'close']
    if scenario == 'protocol': collector.assert_not_called()
    if scenario != 'success': assert 'CONCLUIDA' not in out.out


def test_parent_timeout_sanitized(monkeypatch, capsys):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda _: 'credencial_sintetica')
    monkeypatch.setattr(supervisor, 'supervise', lambda *_: {'motivo':'timeout'})
    assert supervisor.main(['--execucao-autorizada', '--modo', 'descobrir-metadados-aso']) == 2
    assert 'credencial_sintetica' not in capsys.readouterr().out


def test_full_worker_runs_guard_then_catalog_without_functional_sql(monkeypatch, capsys):
    connection = Connection()
    connection.identity = ('engine', 'db', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    guard_cursor = connection.cursor
    catalog = Cursor()
    def cursor():
        return guard_cursor() if len(connection.cursors) < 1 else catalog
    connection.cursor = cursor
    payload = {'mode':'descobrir-metadados-aso', 'server':'engine', 'database':'db',
               'file_identity':r'C:\dados\base.db', 'uid':'EXTERNO', 'pwd':'credencial_sintetica'}
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=lambda *_a, **_k: connection))
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: verifier)
    assert supervisor._worker() == 0
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result['correspondencia_semantica'] == 'INCONCLUSIVA'
    assert result['consistencia_transacional'] == 'NAO_VERIFICADA'
    assert connection.rolled_back and connection.closed and catalog.closed
    assert all(c.closed for c in connection.cursors)
    assert 'credencial_sintetica' not in output.out + output.err
    assert all(kind in {'tables', 'columns', 'primaryKeys', 'foreignKeys'} for kind, _ in catalog.calls)


@pytest.mark.parametrize('bad', [None, 1, [], {'nome':'FO_EXAME'}])
def test_invalid_object_type_rejected(bad):
    report = discovery._empty()
    report['objetos'] = [bad]
    with pytest.raises((ValueError, TypeError)):
        discovery.validate(report)


def test_actual_112_kib_serialization_boundary():
    def make(count):
        report = discovery._empty()
        report['descoberta'] = 'CANDIDATOS_ENCONTRADOS'
        for i in range((count + 127) // 128):
            size = min(128, count - 128 * i)
            report['objetos'].append({'nome':f'EXAME_{i}', 'proprietario':'bethadba', 'tipo':'TABLE',
                'origem':'DIRETO', 'criterios':['EXAME'], 'colunas':[
                    {'nome':f'COL_{j}', 'tipo':'X', 'nulidade':'NAO_NULO', 'ordinal':j+1}
                    for j in range(size)], 'pk':[], 'fks':[]})
        return report
    lower, upper = 1, 40 * 128
    while lower < upper:
        mid = (lower + upper + 1) // 2
        if len(discovery._encoded(make(mid))) <= discovery.MAX_BYTES:
            lower = mid
        else:
            upper = mid - 1
    exact = make(lower)
    gap = discovery.MAX_BYTES - len(discovery._encoded(exact))
    assert 0 <= gap <= 127
    exact['objetos'][-1]['colunas'][-1]['tipo'] += 'X' * gap
    assert len(discovery._encoded(exact)) == 112 * 1024
    discovery.validate(exact)
    below = json.loads(json.dumps(exact))
    below['objetos'][-1]['colunas'][-1]['tipo'] = below['objetos'][-1]['colunas'][-1]['tipo'][:-1]
    if below['objetos'][-1]['colunas'][-1]['tipo']:
        assert len(discovery._encoded(below)) == discovery.MAX_BYTES - 1
        discovery.validate(below)
    above = json.loads(json.dumps(exact))
    above['objetos'][-1]['colunas'][-1]['tipo'] += 'X'
    assert len(discovery._encoded(above)) == discovery.MAX_BYTES + 1
    result = discovery._fit(above)
    assert result['objetos'] == [] and result['limites_atingidos'] == ['SAIDA']
    assert result['completude'] == 'INCOMPLETA'
    discovery.validate(result)
