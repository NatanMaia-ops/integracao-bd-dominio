import importlib.util
import io
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_verify_sqlanywhere17_metadata import Connection, module as verifier

root = Path(__file__).resolve().parents[1]
def load(name):
    spec = importlib.util.spec_from_file_location(name, root / 'scripts' / (name + '.py'))
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


collector = load('diagnose_company_relationship')
supervisor = load('supervise_sqlanywhere17_metadata')


def evidence():
    tables = {}
    for name, columns in {'geempre': ('codi_emp',), 'fofiliais': ('codi_emp', 'i_filiais'),
                          'foempregados': ('codi_emp', 'i_empregados', 'i_filiais')}.items():
        tables[name] = {'estado': 'CONFIRMADO', 'chave_primaria_candidata': 'CONFIRMADO',
                        'colunas': {col: {'estado': 'CONFIRMADO'} for col in columns}}
    return {'tabelas': tables, 'relacionamentos': {'empregado_empresa': 'INCONCLUSIVO', 'empregado_filial': 'CONFIRMADO'}}


def test_separate_formal_and_observed_counters():
    cursor = Mock()
    cursor.fetchmany.return_value = [(7, 0, 7, 0, 0, 7, 0, 0)]
    result = collector.collect(SimpleNamespace(cursor=lambda: cursor), SimpleNamespace(collect=lambda _: evidence()))
    assert result['fk_direta'] == 'INCONCLUSIVO' and result['contadores']['direto_unicos'] == 7
    assert result['fk_filial'] == 'CONFIRMADO' and result['contadores']['filial_unicos'] == 7
    assert cursor.execute.call_args.args == (collector.QUERY, (1,))
    cursor.close.assert_called_once()


def test_missing_metadata_never_runs_aggregate():
    data = evidence()
    data['tabelas']['geempre']['chave_primaria_candidata'] = 'INCONCLUSIVO'
    conn = SimpleNamespace(cursor=Mock())
    with pytest.raises(ValueError):
        collector.collect(conn, SimpleNamespace(collect=lambda _: data))
    conn.cursor.assert_not_called()


def test_real_aggregate_over_synthetic_rows():
    conn = sqlite3.connect(':memory:')
    try:
        conn.execute("ATTACH DATABASE ':memory:' AS bethadba")
        conn.execute('CREATE TABLE bethadba.geempre (codi_emp INTEGER)')
        conn.execute('CREATE TABLE bethadba.fofiliais (codi_emp INTEGER, i_filiais INTEGER)')
        conn.execute('CREATE TABLE bethadba.foempregados (codi_emp INTEGER, i_empregados INTEGER, i_filiais INTEGER)')
        conn.executemany('INSERT INTO bethadba.geempre VALUES (?)', [(1,), (1,), (2,)])
        conn.executemany('INSERT INTO bethadba.fofiliais VALUES (?,?)', [(1, 1), (2, 1)])
        conn.executemany('INSERT INTO bethadba.foempregados VALUES (?,?,?)', [(1, 10, 1), (2, 20, 1), (2, 20, 1), (3, 30, 1)])
        report = collector.collect(conn, SimpleNamespace(collect=lambda _: evidence()))
        assert report['contadores'] == dict(zip(collector.FIELDS, (4, 1, 2, 1, 1, 2, 1, 1)))
    finally:
        conn.close()


@pytest.mark.parametrize('failure', ['identity', 'protocol', 'query', 'rollback', 'close'])
def test_worker_guards_and_cleanup(monkeypatch, capsys, failure):
    connection = Connection()
    connection.identity = ('wrong' if failure == 'identity' else 'engine', 'banco', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    if failure == 'protocol':
        connection.identity = ('engine', 'banco', r'C:\dados\base.db', 'EXTERNO', 'TCPIP')
    if failure in ('rollback', 'close'):
        setattr(connection, failure, Mock(side_effect=RuntimeError('fixture_secret')))
    fake = SimpleNamespace(collect=Mock(side_effect=RuntimeError('fixture_secret')) if failure == 'query' else Mock(return_value={'fake': 1}), validate=lambda _: None)
    monkeypatch.setattr(supervisor, '_load_company_relation', lambda: fake)
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: verifier)
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=lambda *_a, **_kw: connection))
    data = {'mode': 'diagnosticar-relacionamento', 'server': 'engine', 'database': 'banco',
            'file_identity': r'C:\dados\base.db', 'uid': 'EXTERNO', 'pwd': 'fixture_secret'}
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(data).encode())))
    assert supervisor._worker() == 2
    out = capsys.readouterr()
    assert 'fixture_secret' not in out.out + out.err and 'fake' not in out.out
    if failure in ('identity', 'protocol'):
        fake.collect.assert_not_called()
    if failure != 'rollback':
        assert connection.rolled_back
    if failure != 'close':
        assert connection.closed


def test_output_rejects_extra_fields_and_invalid_totals():
    report = {'fk_direta': 'INCONCLUSIVO', 'fk_filial': 'CONFIRMADO',
              'contadores': dict(zip(collector.FIELDS, (7, 0, 7, 0, 0, 7, 0, 0)))}
    collector.validate(report)
    with pytest.raises(ValueError):
        collector.validate(dict(report, nome='exposição'))
    report['contadores']['direto_unicos'] = 6
    with pytest.raises(ValueError):
        collector.validate(report)


def test_parent_contract(monkeypatch, capsys):
    report = {'fk_direta': 'INCONCLUSIVO', 'fk_filial': 'CONFIRMADO',
              'contadores': dict(zip(collector.FIELDS, (7, 0, 7, 0, 0, 7, 0, 0)))}
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda _: 'fixture_secret')
    send = Mock(return_value={'motivo': 'concluido', 'exit_code': 0, 'output': json.dumps(report).encode()})
    monkeypatch.setattr(supervisor, 'supervise', send)
    args = ['--execucao-autorizada', '--modo', 'diagnosticar-relacionamento']
    assert supervisor.main(args) == 0
    out = capsys.readouterr()
    assert json.loads(out.out) == report and 'fixture_secret' not in out.out + out.err
    send.reset_mock()
    assert supervisor.main(args + ['--empresa', '1']) == 2
    send.assert_not_called()
