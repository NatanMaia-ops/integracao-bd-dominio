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
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


module = load('discover_aso_metadata')
supervisor = load('supervise_sqlanywhere17_metadata')


class Catalog:
    def __init__(self, names=()):
        self.names, self.calls, self.rows, self.closed = list(names), [], [], False

    def tables(self, *, table, schema):
        assert schema == 'bethadba'
        self.calls.append(table)
        search = table.strip('%').replace('_', '').upper()
        self.rows = [(None, owner, name, kind) for owner, name, kind in self.names if search in name.replace('_', '').upper()]
        return self

    def fetchmany(self, count):
        return self.rows[:count]

    def close(self):
        self.closed = True


def collect(catalog):
    return module.collect_inventory(SimpleNamespace(cursor=lambda: catalog))


def test_priority_deduplication_scope_and_criteria():
    exact = module.EXACT[0]
    cursor = Catalog([('bethadba', exact, 'TABLE'), ('bethadba', 'VW_EXAME', 'VIEW'),
                      ('outside', 'FO_EXAME_PRIVADO', 'TABLE')])
    report = collect(cursor)
    assert cursor.calls[:4] == [module.EXACT[0], module.EXACT[0].lower(), module.EXACT[1], module.EXACT[1].lower()]
    assert [o['nome'] for o in report['objetos']] == [exact, 'VW_EXAME']
    assert set(report['objetos'][0]['criterios']) == {'NOME_EXATO', 'ATESTAD', 'OCUPAC'}
    assert report['objetos'][1]['tipo'] == 'VIEW'
    assert report['quantidade_retornada'] == report['quantidade_observada_limitada'] == 2
    assert cursor.closed and report['completude'] == 'SEM_TRUNCAMENTO_DETECTADO'
    assert 'FO_EXAME_PRIVADO' not in json.dumps(report)
    module.validate_inventory(report)


def test_empty_is_not_absence_proof():
    report = collect(Catalog())
    assert report['descoberta'] == 'SEM_CANDIDATOS'
    assert report['quantidade_total'] == 'DESCONHECIDA'
    assert report['visibilidade_catalogo'] == 'NAO_COMPROVADA'


def test_large_pattern_preserves_exact_and_continues():
    exact = module.EXACT[0]
    names = [('bethadba', exact, 'TABLE')] + [('bethadba', f'EXAME_{i:04}', 'TABLE') for i in range(600)] + [('bethadba', 'VW_MEDIC', 'VIEW')]
    cursor = Catalog(names)
    report = collect(cursor)
    assert report['objetos'][0]['nome'] == exact
    assert report['quantidade_retornada'] > 0
    assert report['completude'] == 'INCOMPLETA'
    assert 'LINHAS_POR_BUSCA' in report['limites_atingidos']
    assert 'OBJETOS' in report['limites_atingidos']
    assert any(x['busca'] == 'EXAME_MAIUSCULO' and x['estado'] == 'TRUNCADA' for x in report['buscas'])
    assert len(cursor.calls) == len(module.INVENTORY_SEARCHES)


def test_unavailable_and_invalid_identifier_are_explicit():
    cursor = Catalog([('bethadba', 'EXAME-INVALIDO', 'TABLE')])
    original = cursor.tables
    def tables(*, table, schema):
        if table == '%SAUDE%': raise RuntimeError('segredo_sintetico')
        return original(table=table, schema=schema)
    cursor.tables = tables
    report = collect(cursor)
    assert report['completude'] == 'INCOMPLETA'
    assert any(x['estado'] == 'INDISPONIVEL' for x in report['buscas'])
    assert 'segredo_sintetico' not in json.dumps(report)


def test_global_limit_marks_searches_not_executed(monkeypatch):
    monkeypatch.setattr(module, 'INVENTORY_MAX_TOTAL_ROWS', 2)
    cursor = Catalog([('bethadba', module.EXACT[0], 'TABLE')])
    report = collect(cursor)
    assert report['objetos'] and report['objetos'][0]['nome'] == module.EXACT[0]
    assert 'LINHAS_TOTAIS' in report['limites_atingidos']
    assert any(x['estado'] == 'NAO_EXECUTADA' for x in report['buscas'])


def test_exact_observed_late_displaces_nonexact_at_object_limit(monkeypatch):
    monkeypatch.setattr(module, 'INVENTORY_MAX_OBJECTS', 2)
    cursor = Catalog()
    def tables(*, table, schema):
        if not table.startswith('%'):
            raise RuntimeError('indisponivel')
        if table.upper() == '%ATESTAD%':
            cursor.rows = [(None, 'bethadba', 'ATESTAD_A', 'TABLE'), (None, 'bethadba', 'ATESTAD_B', 'TABLE')]
        elif table.upper() == '%OCUPAC%':
            cursor.rows = [(None, 'bethadba', module.EXACT[0], 'TABLE')]
        else:
            cursor.rows = []
        return cursor
    cursor.tables = tables
    report = collect(cursor)
    assert report['objetos'][0]['nome'] == module.EXACT[0]
    assert report['objetos'][0]['criterios'] == ['OCUPAC']
    assert 'OBJETOS' in report['limites_atingidos']
    assert report['completude'] == 'INCOMPLETA'


def test_output_truncation_keeps_priority_and_is_deterministic(monkeypatch):
    names = [('bethadba', module.EXACT[0], 'TABLE')] + [('bethadba', f'EXAME_{i:03}', 'TABLE') for i in range(30)]
    complete = collect(Catalog(names))
    budget = module._inventory_size(dict(complete, objetos=complete['objetos'][:4], quantidade_retornada=4, completude='INCOMPLETA', limites_atingidos=['SAIDA']))
    monkeypatch.setattr(module, 'MAX_BYTES', budget)
    first = collect(Catalog(names))
    second = collect(Catalog(list(reversed(names))))
    assert first == second and first['objetos'][0]['nome'] == module.EXACT[0]
    assert 0 < first['quantidade_retornada'] < first['quantidade_observada_limitada']
    assert 'SAIDA' in first['limites_atingidos'] and module._inventory_size(first) <= budget
    module.validate_inventory(first)


@pytest.mark.parametrize('offset', [-1, 0, 1])
def test_budget_boundaries(monkeypatch, offset):
    report = collect(Catalog([('bethadba', module.EXACT[0], 'TABLE'), ('bethadba', 'EXAME_X', 'VIEW')]))
    size = module._inventory_size(report)
    monkeypatch.setattr(module, 'MAX_BYTES', size + offset)
    if offset < 0:
        module._inventory_fit(report)
        assert 'SAIDA' in report['limites_atingidos']
        assert report['objetos'][0]['nome'] == module.EXACT[0]
        assert module._inventory_size(report) <= module.MAX_BYTES
    else:
        module._inventory_fit(report)
        assert module._inventory_size(report) <= module.MAX_BYTES


@pytest.mark.parametrize('field,value', [('extra', 1), ('identidade', 'NAO'), ('versao', True), ('correspondencia_semantica', 'CONFIRMADA'), ('quantidade_retornada', -1)])
def test_rejects_invalid_contract(field, value):
    report = collect(Catalog())
    report[field] = value
    with pytest.raises((ValueError, TypeError)): module.validate_inventory(report)


def test_supervisor_accepts_and_rejects_extra(monkeypatch, capsys):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda _: 'credencial_sintetica')
    report = collect(Catalog())
    runner = Mock(return_value={'motivo':'concluido','exit_code':0,'output':json.dumps(report).encode()})
    monkeypatch.setattr(supervisor, 'supervise', runner)
    args = ['--execucao-autorizada','--modo','listar-candidatos-aso']
    assert supervisor.main(args) == 0
    assert 'credencial_sintetica' not in capsys.readouterr().out
    report['extra'] = 'segredo_sintetico'
    runner.return_value['output'] = json.dumps(report).encode()
    assert supervisor.main(args) == 2
    assert 'segredo_sintetico' not in capsys.readouterr().out
    runner.reset_mock()
    assert supervisor.main(args + ['--empresa','6']) == 2
    runner.assert_not_called()


@pytest.mark.parametrize('scenario', ['success','identity','protocol','connect','rollback','close'])
def test_worker_guard(monkeypatch, capsys, scenario):
    connection = Connection()
    connection.identity = ('engine','db',r'C:\dados\base.db','EXTERNO','SharedMemory')
    if scenario == 'identity': connection.identity = ('other','db',r'C:\dados\base.db','EXTERNO','SharedMemory')
    if scenario == 'protocol': connection.identity = ('engine','db',r'C:\dados\base.db','EXTERNO','TCPIP')
    catalog = Catalog([('bethadba','EXAME_SINTETICO','VIEW')])
    base_cursor = connection.cursor
    connection.cursor = lambda: base_cursor() if len(connection.cursors) < 1 else catalog
    cleanup = []
    def rollback():
        cleanup.append('rollback')
        if scenario == 'rollback': raise RuntimeError('mensagem_sintetica')
    def close():
        cleanup.append('close')
        if scenario == 'close': raise RuntimeError('mensagem_sintetica')
    connection.rollback, connection.close = rollback, close
    def connect(*_a, **_k):
        if scenario == 'connect': raise RuntimeError('mensagem_sintetica')
        return connection
    payload = {'mode':'listar-candidatos-aso','server':'engine','database':'db','file_identity':r'C:\dados\base.db','uid':'EXTERNO','pwd':'credencial_sintetica'}
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=connect))
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: verifier)
    assert supervisor._worker() == (0 if scenario == 'success' else 2)
    out = capsys.readouterr()
    assert 'credencial_sintetica' not in out.out + out.err and 'mensagem_sintetica' not in out.out + out.err
    if scenario != 'connect': assert cleanup == ['rollback','close']
    if scenario in ('identity','protocol'): assert not catalog.calls
    if scenario == 'success': assert json.loads(out.out)['objetos'] and catalog.closed


def test_timeout_in_parent(monkeypatch, capsys):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda _: 'credencial_sintetica')
    monkeypatch.setattr(supervisor, 'supervise', lambda *_: {'motivo':'timeout'})
    assert supervisor.main(['--execucao-autorizada','--modo','listar-candidatos-aso']) == 2
    assert 'timeout' in capsys.readouterr().out


def test_real_112_kib_boundary_and_exact_priority():
    report = collect(Catalog())
    report['descoberta'] = 'CANDIDATOS_ENCONTRADOS'
    report['objetos'] = [{'nome': module.EXACT[0], 'proprietario': module.OWNER, 'tipo': 'TABLE', 'criterios':['NOME_EXATO']}]
    stem = 'ATESTAD_EXAME_SAUDE_OCUPAC_MEDIC_ASO_2220_MONITOR_'
    for i in range(499):
        prefix = stem + f'{i:03}_'
        report['objetos'].append({'nome': prefix + 'Z' * (128-len(prefix)), 'proprietario':module.OWNER,
                                  'tipo':'TABLE', 'criterios':list(module.TOKENS)})
        report['quantidade_retornada'] = report['quantidade_observada_limitada'] = len(report['objetos'])
        report['linhas_examinadas'] = len(report['objetos'])
        if module._inventory_size(report) >= module.MAX_BYTES: break
    excess = module._inventory_size(report) - module.MAX_BYTES
    assert excess >= 1
    for obj in reversed(report['objetos'][1:]):
        removable = len(obj['nome']) - len(stem) - 4
        trim = min(removable, excess)
        if trim:
            obj['nome'] = obj['nome'][:-trim]
            excess -= trim
        if excess == 0: break
    assert excess == 0 and module._inventory_size(report) == 112 * 1024
    module.validate_inventory(report)
    below = json.loads(json.dumps(report))
    below['objetos'][-1]['nome'] = below['objetos'][-1]['nome'][:-1]
    assert module._inventory_size(below) == module.MAX_BYTES - 1
    module.validate_inventory(below)
    above = json.loads(json.dumps(report))
    above['objetos'][-1]['nome'] += 'Z'
    assert module._inventory_size(above) == module.MAX_BYTES + 1
    module._inventory_fit(above)
    module.validate_inventory(above)
    assert above['objetos'][0]['nome'] == module.EXACT[0]
    assert above['quantidade_retornada'] > 0 and 'SAIDA' in above['limites_atingidos']


def test_contract_rejects_unreported_search_truncation():
    report = collect(Catalog())
    report['buscas'][0]['estado'] = 'TRUNCADA'
    report['completude'] = 'INCOMPLETA'
    with pytest.raises(ValueError):
        module.validate_inventory(report)
