import importlib.util
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_verify_sqlanywhere17_metadata import Connection, module as verifier

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / (name + '.py'))
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


detail = load('detail_aso_candidates')
supervisor = load('supervise_sqlanywhere17_metadata')


class Cursor:
    def __init__(self):
        self.rows, self.calls, self.closed = [], [], False
        self.failure, self.overflow, self.absent = None, None, set()

    def tables(self, *, table, schema):
        assert table in detail.TABLES and schema == detail.OWNER
        self.calls.append(('tables', table))
        if self.failure == 'tables': raise RuntimeError('mensagem_bruta')
        self.rows = [] if table in self.absent else [(None, 'BETHADBA', table.lower(), 'TABLE'), (None, 'OUTRO', table, 'TABLE'), (None, 'bethadba', table + 'X', 'TABLE')]
        if self.overflow == 'tables': self.rows = [self.rows[0]] * 129
        return self

    def columns(self, *, table, schema):
        assert table in detail.TABLES and schema == detail.OWNER
        self.calls.append(('columns', table))
        if self.failure == 'columns': raise RuntimeError('mensagem_bruta')
        row = [None] * 18
        row[1:4] = ['bethadba', table, 'ID']
        row[5], row[10], row[16] = 'INTEGER', 0, 1
        self.rows = [row] * (129 if self.overflow == 'columns' else 1)
        return self

    def primaryKeys(self, *, table, schema):
        assert table in detail.TABLES and schema == detail.OWNER
        self.calls.append(('primaryKeys', table))
        if self.failure == 'primaryKeys': raise RuntimeError('mensagem_bruta')
        self.rows = [(None, 'bethadba', table, 'B', 2, None), (None, 'bethadba', table, 'A', 1, None)]
        if self.overflow == 'primaryKeys': self.rows = self.rows * 17
        return self

    def foreignKeys(self, **kwargs):
        assert set(kwargs) in ({'foreignTable', 'foreignSchema'}, {'table', 'schema'})
        table = kwargs.get('foreignTable', kwargs.get('table'))
        assert table in detail.TABLES and kwargs.get('foreignSchema', kwargs.get('schema')) == detail.OWNER
        self.calls.append(('foreignKeys', table))
        if self.failure == 'foreignKeys': raise RuntimeError('mensagem_bruta')
        if 'foreignTable' in kwargs:
            self.rows = [(None, 'bethadba', 'REFERENCIADA', 'B', None, 'bethadba', table, 'Y', 2, None, None, 'FK_X', None, None),
                         (None, 'bethadba', 'REFERENCIADA', 'A', None, 'bethadba', table, 'X', 1, None, None, 'FK_X', None, None),
                         (None, 'OUTRO', 'IDENTIFICADOR_EXTERNO', 'A', None, 'bethadba', table, 'X', 1, None, None, 'FK_Y', None, None)]
        else:
            self.rows = [(None, 'bethadba', table, 'A', None, 'bethadba', 'REFERENCIADORA', 'X', 1, None, None, 'FK_Z', None, None)]
        if self.overflow == 'foreignKeys': self.rows = self.rows * 129
        return self

    def fetchmany(self, limit):
        return self.rows[:limit]

    def close(self):
        self.closed = True


def collect(cursor=None):
    cursor = cursor or Cursor()
    return detail.collect(SimpleNamespace(cursor=lambda: cursor))


def test_fixed_tables_columns_composite_keys_and_directions():
    cursor = Cursor()
    report = collect(cursor)
    assert [x['nome'] for x in report['objetos']] == list(detail.TABLES)
    assert report['objetos_identificados'] == 4 and cursor.closed
    obj = report['objetos'][0]
    assert obj['secoes']['pk']['linhas'] == ['A', 'B']
    assert obj['secoes']['colunas']['linhas'] == [{'nome':'ID','tipo':'INTEGER','nulidade':'NAO_NULO','ordinal':1}]
    outgoing = obj['secoes']['fks_saida']['linhas']
    assert any(f['externa'] and f['objeto'] is None for f in outgoing)
    assert next(f for f in outgoing if not f['externa'])['componentes'] == [
        {'ordem':1,'origem':'X','destino':'A'}, {'ordem':2,'origem':'Y','destino':'B'}]
    assert obj['secoes']['fks_entrada']['linhas'][0]['objeto'] == 'REFERENCIADORA'
    assert 'IDENTIFICADOR_EXTERNO' not in json.dumps(report)
    assert all(name in detail.TABLES for _, name in cursor.calls)
    assert [n for method,n in cursor.calls if method == 'tables'] == list(detail.TABLES)
    detail.validate(report)


def test_missing_object_has_unexecuted_sections():
    cursor = Cursor()
    cursor.absent.add(detail.TABLES[0])
    report = collect(cursor)
    obj = report['objetos'][0]
    assert obj['identificacao'] == 'AUSENTE_OU_INVISIVEL'
    assert all(x['estado'] == 'NAO_EXECUTADA' for x in obj['secoes'].values())
    assert report['completude'] == 'INCOMPLETA'


def test_empty_keys_and_nullable_unknown_are_distinct():
    cursor = Cursor()
    def no_keys(**_kwargs):
        cursor.rows = []
        return cursor
    cursor.primaryKeys = no_keys
    original_columns = cursor.columns
    def columns(**kwargs):
        original_columns(**kwargs)
        cursor.rows[0][10] = None
        cursor.rows[0][16] = None
        return cursor
    cursor.columns = columns
    report = collect(cursor)
    obj = report['objetos'][0]
    assert obj['secoes']['pk'] == {'estado':'AUSENCIA_OBSERVADA', 'linhas':[]}
    assert obj['secoes']['colunas']['linhas'][0]['nulidade'] == 'INDETERMINADA'
    assert obj['secoes']['colunas']['linhas'][0]['ordinal'] is None


def test_invalid_composite_fk_is_unavailable_not_partial():
    cursor = Cursor()
    original = cursor.foreignKeys
    def foreignKeys(**kwargs):
        original(**kwargs)
        if 'foreignTable' in kwargs:
            cursor.rows = cursor.rows[:1]  # sequence 2 without sequence 1
        return cursor
    cursor.foreignKeys = foreignKeys
    report = collect(cursor)
    assert report['objetos'][0]['secoes']['fks_saida'] == {'estado':'INDISPONIVEL', 'linhas':None}
    assert report['completude'] == 'INCOMPLETA'


@pytest.mark.parametrize('operation,section', [('tables',None),('columns','colunas'),('primaryKeys','pk'),('foreignKeys','fks_saida')])
def test_unavailable_metadata_is_not_empty(operation, section):
    cursor = Cursor()
    cursor.failure = operation
    report = collect(cursor)
    assert report['completude'] == 'INCOMPLETA'
    if section:
        assert report['objetos'][0]['secoes'][section] == {'estado':'INDISPONIVEL', 'linhas':None}
    assert 'mensagem_bruta' not in json.dumps(report)


@pytest.mark.parametrize('operation,label,section', [('tables','TABELAS',None),('columns','COLUNAS','colunas'),('primaryKeys','PK','pk'),('foreignKeys','FK','fks_saida')])
def test_row_limits_mark_truncation(operation, label, section):
    cursor = Cursor()
    cursor.overflow = operation
    report = collect(cursor)
    assert label in report['limites_atingidos'] and report['completude'] == 'INCOMPLETA'
    if section: assert report['objetos'][0]['secoes'][section] == {'estado':'TRUNCADA', 'linhas':None}
    if operation == 'foreignKeys':
        assert report['objetos'][0]['secoes']['fks_entrada'] == {'estado':'NAO_EXECUTADA', 'linhas':None}
        assert sum(kind == 'foreignKeys' for kind, _ in cursor.calls) == 4


def test_output_budget_preserves_priority_and_complete_sections(monkeypatch):
    report = collect()
    main_cols = report['objetos'][0]['secoes']['colunas']
    target = detail._encoded(report)
    monkeypatch.setattr(detail, 'MAX_BYTES', len(target) - 100)
    detail._reduce(report)
    detail.validate(report)
    assert report['objetos'][0]['secoes']['colunas'] == main_cols
    assert report['completude'] == 'INCOMPLETA' and 'SAIDA' in report['limites_atingidos']
    assert any(s['estado'] == 'OMITIDA_ORCAMENTO' and s['linhas'] is None for o in report['objetos'] for s in o['secoes'].values())


def test_actual_output_budget_boundary_and_priority():
    report = collect()
    for obj in report['objetos']:
        obj['secoes']['fks_entrada'] = detail._section('AUSENCIA_OBSERVADA', [])
        obj['secoes']['fks_saida'] = detail._section('EXECUTADA', [{
            'externa':False, 'objeto':'REFERENCIA',
            'componentes':[{'ordem':i+1, 'origem':'A'*128, 'destino':'B'*128} for i in range(128)]}])
    excess = len(detail._encoded(report)) - detail.MAX_BYTES
    assert excess > 0
    for obj in reversed(report['objetos']):
        for part in reversed(obj['secoes']['fks_saida']['linhas'][0]['componentes']):
            trim = min(127, excess)
            part['origem'] = part['origem'][:-trim] if trim else part['origem']
            excess -= trim
            if not excess: break
        if not excess: break
    assert excess == 0 and len(detail._encoded(report)) == 112 * 1024
    detail.validate(report)
    below = json.loads(json.dumps(report))
    adjustable = next(part for obj in reversed(below['objetos']) for part in reversed(obj['secoes']['fks_saida']['linhas'][0]['componentes']) if len(part['origem']) > 1)
    adjustable['origem'] = adjustable['origem'][:-1]
    assert len(detail._encoded(below)) == detail.MAX_BYTES - 1
    detail.validate(below)
    above = json.loads(json.dumps(report))
    adjustable = next(part for obj in reversed(above['objetos']) for part in reversed(obj['secoes']['fks_saida']['linhas'][0]['componentes']) if len(part['origem']) < 128)
    adjustable['origem'] += 'A'
    assert len(detail._encoded(above)) == detail.MAX_BYTES + 1
    detail._reduce(above)
    detail.validate(above)
    assert above['objetos'][0]['secoes']['colunas']['estado'] == 'EXECUTADA'
    assert above['objetos'][0]['secoes']['pk']['estado'] == 'EXECUTADA'
    assert above['objetos'][0]['secoes']['fks_saida']['estado'] == 'EXECUTADA'
    assert 'SAIDA' in above['limites_atingidos']


@pytest.mark.parametrize('field,value', [('extra', 1), ('correspondencia_semantica','CONFIRMADA'), ('objetos_identificados', 3), ('versao', True)])
def test_strict_contract_rejects_invalid_report(field, value):
    report = collect()
    report[field] = value
    with pytest.raises((ValueError, TypeError)): detail.validate(report)


def test_parent_mode_validates_arguments_and_output(monkeypatch, capsys):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    prompt = Mock(return_value='credencial_sintetica')
    monkeypatch.setattr(supervisor.getpass, 'getpass', prompt)
    report = collect()
    runner = Mock(return_value={'motivo':'concluido','exit_code':0,'output':json.dumps(report).encode()})
    monkeypatch.setattr(supervisor, 'supervise', runner)
    args = ['--execucao-autorizada','--modo','detalhar-candidatos-aso']
    assert supervisor.main(args) == 0
    assert 'credencial_sintetica' not in capsys.readouterr().out
    runner.reset_mock(); prompt.reset_mock()
    assert supervisor.main(args + ['--empresa','6']) == 2
    runner.assert_not_called(); prompt.assert_not_called()


def test_parent_rejects_invalid_output_and_timeout(monkeypatch, capsys):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda _: 'senha_sintetica')
    report = collect()
    report['extra'] = 'segredo_sintetico'
    runner = Mock(return_value={'motivo':'concluido','exit_code':0,'output':json.dumps(report).encode()})
    monkeypatch.setattr(supervisor, 'supervise', runner)
    args = ['--execucao-autorizada','--modo','detalhar-candidatos-aso']
    assert supervisor.main(args) == 2
    assert 'segredo_sintetico' not in capsys.readouterr().out
    runner.return_value = {'motivo':'timeout'}
    assert supervisor.main(args) == 2
    assert 'timeout' in capsys.readouterr().out


@pytest.mark.parametrize('scenario', ['success','identity','protocol','connect','rollback','cursor','close'])
def test_worker_uses_shmem_guard_and_cleanup(monkeypatch, capsys, scenario):
    connection = Connection()
    connection.identity = ('engine','db',r'C:\dados\base.db','EXTERNO','SharedMemory')
    if scenario == 'identity': connection.identity = ('other','db',r'C:\dados\base.db','EXTERNO','SharedMemory')
    if scenario == 'protocol': connection.identity = ('engine','db',r'C:\dados\base.db','EXTERNO','TCPIP')
    catalog = Cursor()
    if scenario == 'cursor':
        def fail_catalog_close():
            raise RuntimeError('segredo_sintetico')
        catalog.close = fail_catalog_close
    base_cursor = connection.cursor
    connection.cursor = lambda: base_cursor() if len(connection.cursors) < 3 else catalog
    calls = []
    def rollback():
        calls.append('rollback')
        if scenario == 'rollback': raise RuntimeError('segredo_sintetico')
    def close():
        calls.append('close')
        if scenario == 'close': raise RuntimeError('segredo_sintetico')
    connection.rollback, connection.close = rollback, close
    def connect(*_a, **_kw):
        if scenario == 'connect': raise RuntimeError('segredo_sintetico')
        return connection
    payload = {'mode':'detalhar-candidatos-aso','server':'engine','database':'db',
               'file_identity':r'C:\dados\base.db','uid':'EXTERNO','pwd':'senha_sintetica'}
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=connect))
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: verifier)
    assert supervisor._worker() == (0 if scenario == 'success' else 2)
    out = capsys.readouterr()
    assert 'senha_sintetica' not in out.out + out.err and 'segredo_sintetico' not in out.out + out.err
    if scenario != 'connect': assert calls == ['rollback','close']
    if scenario in ('identity','protocol'): assert not catalog.calls
    if scenario == 'success': assert json.loads(out.out)['objetos_identificados'] == 4 and catalog.closed
