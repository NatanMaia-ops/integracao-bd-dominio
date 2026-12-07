import importlib.util
import json
import sqlite3
import io
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from test_verify_sqlanywhere17_metadata import Connection, module as verifier
from test_diagnose_company_functional import cursor_with_results, evidence

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


diagnostic = load('diagnose_vacation_discrepancy')
functional = load('diagnose_company_functional')
supervisor = load('supervise_sqlanywhere17_metadata')
DAY = date(2026, 11, 30)


def example():
    return {'versao': 1, 'execucao': 'CONCLUIDA', 'diagnostico': 'EXECUTADO',
            'correspondencia': 'INCONCLUSIVA', 'interpretacao': 'PROVISORIA',
            'agregados': {'trabalhando_sem_persistidos': 1, 'trabalhando_sem_selecionaveis': 1,
                          'periodos_persistidos_empresa': 3, 'periodos_selecionaveis': 2,
                          'sem_situacao_com_periodos': 1, 'periodos_sem_situacao': 1,
                          'trabalhando': 2, 'sem_situacao': 1, 'periodos_trabalhando': 1,
                          'dias_nulos': 1, 'dias_nulos_trabalhando': 0,
                          'dias_gozados': '30.00', 'dias_gozados_trabalhando': '30.00'},
            'distribuicao': [{'codigo': 3, 'quantidade': 2, 'dias_gozados': '30.00',
                              'quantidade_trabalhando': 1, 'dias_gozados_trabalhando': '30.00',
                              'dias_nulos': 1, 'dias_nulos_trabalhando': 0}]}


def test_contract_accepts_aggregate_and_unconfirmed_correspondence():
    diagnostic.validate(example(), 6, DAY, functional)


@pytest.mark.parametrize('field,value', [('trabalhando', 0), ('periodos_selecionaveis', 4),
                                          ('dias_nulos', 0), ('dias_gozados', 'NaN'),
                                          ('dias_gozados', '29.99'), ('sem_situacao', -1)])
def test_contract_rejects_inconsistent_aggregates(field, value):
    report = example()
    report['agregados'][field] = value
    with pytest.raises(ValueError):
        diagnostic.validate(report, 6, DAY, functional)


def test_rejects_extra_fields_and_confirmed_correspondence():
    report = example()
    report['pessoa'] = 123
    with pytest.raises(ValueError):
        diagnostic.validate(report, 6, DAY, functional)
    report = example()
    report['correspondencia'] = 'CONFIRMADA'
    with pytest.raises(ValueError):
        diagnostic.validate(report, 6, DAY, functional)


def test_metadata_failure_prevents_complementary_queries():
    conn = SimpleNamespace(cursor=Mock())
    fake = SimpleNamespace(collect=Mock(side_effect=ValueError('metadados')))
    with pytest.raises(ValueError):
        diagnostic.collect(conn, None, fake, company=6, day=DAY)
    conn.cursor.assert_not_called()


def test_sql_is_fixed_scoped_and_parameters_include_company():
    assert 'v.codi_emp=?' in diagnostic.SQL_SUFFIX
    assert 'e.duplicidade=1 AND e.caminho=1' in diagnostic.SQL_SUFFIX
    assert 'FROM bethadba.foferias_aquisitivos' in diagnostic.SQL_SUFFIX
    assert 'DATA_REAL <= ?' not in diagnostic.SQL_SUFFIX  # supplied by BASE
    assert 'a.data_real <= ?' in functional.BASE and 'a.data_fim >= ?' in functional.BASE


def test_parent_mode_validates_output_and_inputs(monkeypatch, capsys):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda _: 'fixture')
    send = Mock(return_value={'motivo': 'concluido', 'exit_code': 0, 'output': json.dumps(example()).encode()})
    monkeypatch.setattr(supervisor, 'supervise', send)
    args = ['--execucao-autorizada', '--modo', 'diagnosticar-ferias', '--empresa', '6', '--data-base', '2026-11-30']
    assert supervisor.main(args) == 0
    assert 'fixture' not in capsys.readouterr().out
    send.reset_mock()
    assert supervisor.main(args[:3] + ['--empresa', '0', '--data-base', '2026-11-30']) == 2
    send.assert_not_called()


def test_synthetic_query_scopes_company_and_counts_unselected_periods():
    conn = sqlite3.connect(':memory:')
    conn.execute("ATTACH DATABASE ':memory:' AS bethadba")
    conn.executescript('''
      CREATE TABLE bethadba.geempre(codi_emp INTEGER);
      CREATE TABLE bethadba.fofiliais(codi_emp INTEGER, i_filiais INTEGER);
      CREATE TABLE bethadba.foempregados(codi_emp INTEGER, i_empregados INTEGER, i_filiais INTEGER, admissao TEXT);
      CREATE TABLE bethadba.foafastamentos(codi_emp INTEGER, i_empregados INTEGER, i_afastamentos INTEGER, data_real TEXT, data_fim TEXT);
      CREATE TABLE bethadba.foferias_aquisitivos(codi_emp INTEGER, i_empregados INTEGER);
      INSERT INTO bethadba.geempre VALUES (6),(7);
      INSERT INTO bethadba.fofiliais VALUES (6,1),(7,1);
      INSERT INTO bethadba.foempregados VALUES (6,1,1,'2020-01-01'),(6,2,1,'2020-01-01'),(6,3,1,'2020-01-01'),(7,1,1,'2020-01-01');
      INSERT INTO bethadba.foafastamentos VALUES (6,1,1,'2026-11-30','2026-11-30'),(6,2,1,'2020-01-01',NULL),(7,1,1,'2020-01-01',NULL);
      INSERT INTO bethadba.foferias_aquisitivos VALUES (6,1),(6,3),(6,99),(7,1);
    ''')
    day = '2026-11-30'
    result = conn.execute(functional.BASE + diagnostic.SQL_SUFFIX, (day,day,day,day,6,6,6)).fetchone()
    assert result == (1, 1, 3, 2, 1, 1)
    conn.close()


@pytest.mark.parametrize('kind', ['duplicado', 'ausente', 'multiplo', 'combinado'])
def test_excluded_periods_for_invalid_identity_and_branch(kind):
    conn = sqlite3.connect(':memory:')
    conn.execute("ATTACH DATABASE ':memory:' AS bethadba")
    conn.executescript('''CREATE TABLE bethadba.geempre(codi_emp INTEGER);
      CREATE TABLE bethadba.fofiliais(codi_emp INTEGER, i_filiais INTEGER);
      CREATE TABLE bethadba.foempregados(codi_emp INTEGER, i_empregados INTEGER, i_filiais INTEGER, admissao TEXT);
      CREATE TABLE bethadba.foafastamentos(codi_emp INTEGER, i_empregados INTEGER, i_afastamentos INTEGER, data_real TEXT, data_fim TEXT);
      CREATE TABLE bethadba.foferias_aquisitivos(codi_emp INTEGER, i_empregados INTEGER);
      INSERT INTO bethadba.geempre VALUES (6);
      INSERT INTO bethadba.foempregados VALUES (6,1,1,'2020-01-01');
      INSERT INTO bethadba.foferias_aquisitivos VALUES (6,1),(6,1);
    ''')
    if kind in ('duplicado', 'combinado'):
        conn.execute("INSERT INTO bethadba.foempregados VALUES (6,1,1,'2020-01-01')")
    if kind in ('duplicado', 'multiplo'):
        conn.execute('INSERT INTO bethadba.fofiliais VALUES (6,1)')
    if kind == 'multiplo':
        conn.execute('INSERT INTO bethadba.fofiliais VALUES (6,1)')
    day = '2026-11-30'
    result = conn.execute(functional.BASE + diagnostic.SQL_SUFFIX, (day,day,day,day,6,6,6)).fetchone()
    assert result[2:4] == (2, 0)
    conn.close()


@pytest.mark.parametrize('status_rows, expected', [
    ([(1,'2026-11-30','2026-11-30')], 1),
    ([(1,'2020-01-01','2026-11-29')], 0),
    ([(1,'2026-12-01',None)], 0),
    ([(1,'2020-01-01',None),(1,'2020-01-01',None)], 0),
    ([(8,'2020-01-01',None)], 0),
    ([], 0),
])
def test_status_dates_and_multiple_rows(status_rows, expected):
    conn = sqlite3.connect(':memory:')
    conn.execute("ATTACH DATABASE ':memory:' AS bethadba")
    conn.executescript('''CREATE TABLE bethadba.geempre(codi_emp INTEGER);
      CREATE TABLE bethadba.fofiliais(codi_emp INTEGER, i_filiais INTEGER);
      CREATE TABLE bethadba.foempregados(codi_emp INTEGER, i_empregados INTEGER, i_filiais INTEGER, admissao TEXT);
      CREATE TABLE bethadba.foafastamentos(codi_emp INTEGER, i_empregados INTEGER, i_afastamentos INTEGER, data_real TEXT, data_fim TEXT);
      CREATE TABLE bethadba.foferias_aquisitivos(codi_emp INTEGER, i_empregados INTEGER);
      INSERT INTO bethadba.geempre VALUES (6); INSERT INTO bethadba.fofiliais VALUES (6,1);
      INSERT INTO bethadba.foempregados VALUES (6,1,1,'2020-01-01');''')
    conn.executemany('INSERT INTO bethadba.foafastamentos VALUES (6,1,?,?,?)', status_rows)
    day = '2026-11-30'
    result = conn.execute(functional.BASE + diagnostic.SQL_SUFFIX, (day,day,day,day,6,6,6)).fetchone()
    assert result[0] == expected
    conn.close()


@pytest.mark.parametrize('scenario', ['sucesso', 'identidade', 'conexao', 'coletor'])
def test_worker_real_guard_for_new_mode(monkeypatch, capsys, scenario):
    connection = Connection()
    connection.identity = ('engine', 'banco', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    if scenario == 'identidade':
        connection.identity = ('outra', 'banco', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    values = {'mode':'diagnosticar-ferias', 'server':'engine', 'database':'banco',
              'file_identity':r'C:\dados\base.db', 'uid':'EXTERNO', 'pwd':'segredo-sintetico',
              'empresa':'6', 'data_base':'2026-11-30'}
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(values).encode())))
    def connect(*args, **kwargs):
        if scenario == 'conexao':
            raise RuntimeError('segredo-sintetico')
        return connection
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=connect))
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: verifier)
    collector = Mock(return_value=example())
    if scenario == 'coletor':
        collector.side_effect = RuntimeError('segredo-sintetico')
    monkeypatch.setattr(supervisor, '_load_vacation_diagnostic', lambda: SimpleNamespace(collect=collector, validate=lambda *args: None))
    assert supervisor._worker() == (0 if scenario == 'sucesso' else 2)
    output = capsys.readouterr()
    assert 'segredo-sintetico' not in output.out + output.err
    if scenario != 'conexao':
        assert connection.rolled_back and connection.closed
        assert all(cursor.closed for cursor in connection.cursors)
    if scenario == 'identidade':
        collector.assert_not_called()


@pytest.mark.parametrize('payload', [b'nao-json', json.dumps(dict(example(), extra='x')).encode()])
def test_parent_rejects_malformed_or_extra_output(monkeypatch, capsys, payload):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda _: 'senha-sintetica')
    monkeypatch.setattr(supervisor, 'supervise', lambda *_: {'motivo':'concluido', 'exit_code':0, 'output':payload})
    assert supervisor.main(['--execucao-autorizada','--modo','diagnosticar-ferias','--empresa','6','--data-base','2026-11-30']) == 2
    assert 'senha-sintetica' not in capsys.readouterr().out


def test_parent_timeout_is_sanitized(monkeypatch, capsys):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda _: 'senha-sintetica')
    monkeypatch.setattr(supervisor, 'supervise', lambda *_: {'motivo':'timeout'})
    assert supervisor.main(['--execucao-autorizada','--modo','diagnosticar-ferias','--empresa','6','--data-base','2026-11-30']) == 2
    out = capsys.readouterr().out
    assert 'timeout' in out and 'senha-sintetica' not in out


@pytest.mark.parametrize('failure', ['metadados', 'relacionamento'])
def test_worker_metadata_failures_stop_new_mode_and_cleanup(monkeypatch, capsys, failure):
    connection = Connection()
    connection.identity = ('engine', 'banco', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    if failure == 'metadados':
        connection.missing_table.add('foferias_aquisitivos')
    else:
        connection.missing_fk.add('ferias_empregado')
    values = {'mode':'diagnosticar-ferias', 'server':'engine', 'database':'banco',
              'file_identity':r'C:\dados\base.db', 'uid':'EXTERNO', 'pwd':'senha-sintetica',
              'empresa':'6', 'data_base':'2026-11-30'}
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(values).encode())))
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=lambda *_a, **_k: connection))
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: verifier)
    assert supervisor._worker() == 2
    assert connection.rolled_back and connection.closed
    assert all(cursor.closed for cursor in connection.cursors)
    output = capsys.readouterr().out
    assert 'senha-sintetica' not in output and 'consulta_metadados_falhou' in output


def test_collect_reconciles_fractional_nulls_and_multiple_periods():
    first = cursor_with_results()
    second = Mock()
    second.fetchmany.return_value = [(0, 0, 4, 3, 1, 1)]
    conn = SimpleNamespace(cursor=Mock(side_effect=[first, second]))
    result = diagnostic.collect(conn, SimpleNamespace(collect=lambda _: evidence()), functional, company=6, day=DAY)
    assert result['correspondencia'] == 'INCONCLUSIVA'
    assert result['agregados']['dias_gozados'] == '120.500'
    assert result['agregados']['dias_nulos'] == 1
    assert result['agregados']['periodos_persistidos_empresa'] == 4
    assert result['agregados']['periodos_selecionaveis'] == 3
    sql, params = second.execute.call_args.args
    assert sql == functional.BASE + diagnostic.SQL_SUFFIX
    assert params == (DAY, DAY, DAY, DAY, 6, 6, 6)
    first.close.assert_called_once()
    second.close.assert_called_once()


@pytest.mark.parametrize('row', [(0, 0, 4, 2, 1, 1), (1, 1, 4, 3, 1, 1)])
def test_collect_rejects_inconsistent_p2_totals(row):
    first, second = cursor_with_results(), Mock()
    second.fetchmany.return_value = [row]
    conn = SimpleNamespace(cursor=Mock(side_effect=[first, second]))
    with pytest.raises(ValueError):
        diagnostic.collect(conn, SimpleNamespace(collect=lambda _: evidence()), functional, company=6, day=DAY)
    assert first.close.called and second.close.called


def test_contract_rejects_distribution_with_impossible_non_null_subset():
    report = example()
    row = report['distribuicao'][0]
    row.update(quantidade=2, dias_nulos=2, dias_gozados=None,
               quantidade_trabalhando=1, dias_nulos_trabalhando=0, dias_gozados_trabalhando='1')
    report['agregados'].update(dias_nulos=2, dias_gozados=None, dias_gozados_trabalhando='1')
    with pytest.raises(ValueError):
        diagnostic.validate(report, 6, DAY, functional)


@pytest.mark.parametrize('rollback_fails,close_fails,cursor_fails,collector_fails', [
    (True, False, False, False), (True, False, False, True),
    (False, True, False, False), (False, False, True, False),
    (True, True, True, True),
])
def test_new_mode_cleanup_failures_are_closed_and_sanitized(monkeypatch, capsys, rollback_fails, close_fails, cursor_fails, collector_fails):
    connection = Connection()
    connection.identity = ('engine', 'banco', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    calls = []
    def rollback():
        calls.append('rollback')
        if rollback_fails:
            raise RuntimeError('senha_nome_matricula_data_driver_sintetico')
    def close():
        calls.append('close')
        if close_fails:
            raise RuntimeError('senha_nome_matricula_data_driver_sintetico')
    connection.rollback, connection.close = rollback, close
    original_cursor = connection.cursor
    def cursor():
        c = original_cursor()
        if cursor_fails:
            def bad_close():
                c.closed = True
                raise RuntimeError('senha_nome_matricula_data_driver_sintetico')
            c.close = bad_close
        return c
    connection.cursor = cursor
    values = {'mode':'diagnosticar-ferias', 'server':'engine', 'database':'banco',
              'file_identity':r'C:\dados\base.db', 'uid':'EXTERNO', 'pwd':'senha_nome_matricula_data_driver_sintetico',
              'empresa':'6', 'data_base':'2026-11-30'}
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(values).encode())))
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=lambda *_a, **_k: connection))
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: verifier)
    collector = Mock(return_value=example())
    if collector_fails:
        collector.side_effect = RuntimeError('senha_nome_matricula_data_driver_sintetico')
    monkeypatch.setattr(supervisor, '_load_vacation_diagnostic', lambda: SimpleNamespace(collect=collector, validate=lambda *args: None))
    assert supervisor._worker() == 2
    assert calls == ['rollback', 'close']
    output = capsys.readouterr()
    assert 'senha_nome_matricula_data_driver_sintetico' not in output.out + output.err
    assert 'CONCLUIDA' not in output.out
