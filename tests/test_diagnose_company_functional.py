"""Testes sintéticos preparados para execução posterior autorizada."""
import importlib.util
import io
import json
import sqlite3
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


module = load('functional_diagnostic', 'scripts/diagnose_company_functional.py')
supervisor = load('functional_supervisor', 'scripts/supervise_sqlanywhere17_metadata.py')


def evidence():
    fields = {'geempre': ('codi_emp',), 'fofiliais': ('codi_emp', 'i_filiais'),
              'foempregados': ('codi_emp', 'i_empregados', 'i_filiais', 'admissao'),
              'foafastamentos': ('codi_emp', 'i_empregados', 'i_afastamentos', 'data_real', 'data_fim'),
              'foferias_aquisitivos': ('codi_emp', 'i_empregados', 'i_ferias_aquisitivos', 'situacao', 'dias_gozados')}
    tables = {name: {'estado': 'CONFIRMADO', 'chave_primaria_candidata': 'CONFIRMADO',
                     'colunas': {field: {'estado': 'CONFIRMADO'} for field in cols}}
              for name, cols in fields.items()}
    return {'tabelas': tables, 'relacionamentos': dict.fromkeys(('empregado_filial', 'afastamento_empregado', 'ferias_empregado'), 'CONFIRMADO')}


def cursor_with_results(company_rows=None):
    cursor = Mock()
    cursor.fetchmany.side_effect = [company_rows if company_rows is not None else [(1,)],
        [(5, 0, 0, 0, 5, 1, 3, 1, 1, 1, 5, 0, 5)], [(None, 1), (1, 1), (8, 1)],
        [(2, 1, 3, 2, Decimal('120.500'), Decimal('90.250'), 1, 0)],
        [(None, 1, None, 0, None, 1, 0), (2, 2, Decimal('120.500'), 2, Decimal('90.250'), 0, 0)]]
    return cursor


@pytest.mark.parametrize('company,day', [('0', '2026-11-30'), ('06', '2026-11-30'), ('-1', '2026-11-30'), ('6', '2026-2-01'), ('6', '2026-02-30'), (6, '2026-11-30')])
def test_invalid_inputs(company, day):
    with pytest.raises(ValueError):
        module.inputs(company, day)


@pytest.mark.parametrize('count', [0, 2])
def test_company_absent_or_duplicate_stops_before_employee_queries(count):
    cursor = cursor_with_results([(count,)])
    with pytest.raises(ValueError):
        module.collect(SimpleNamespace(cursor=lambda: cursor), SimpleNamespace(collect=lambda _: evidence()), company=6, day=date(2026, 11, 30))
    assert cursor.execute.call_count == 1
    cursor.close.assert_called_once()


@pytest.mark.parametrize('relation', ['empregado_filial', 'afastamento_empregado', 'ferias_empregado'])
def test_missing_relationship_blocks_all_data_queries(relation):
    metadata = evidence()
    metadata['relacionamentos'][relation] = 'INCONCLUSIVO'
    conn = SimpleNamespace(cursor=Mock())
    with pytest.raises(ValueError):
        module.collect(conn, SimpleNamespace(collect=lambda _: metadata), company=6, day=date(2026, 11, 30))
    conn.cursor.assert_not_called()


@pytest.mark.parametrize('table', ['geempre', 'fofiliais', 'foempregados', 'foafastamentos', 'foferias_aquisitivos'])
def test_inconclusive_metadata_blocks_queries(table):
    metadata = evidence()
    metadata['tabelas'][table]['estado'] = 'INCONCLUSIVO'
    conn = SimpleNamespace(cursor=Mock())
    with pytest.raises(ValueError):
        module.collect(conn, SimpleNamespace(collect=lambda _: metadata), company=6, day=date(2026, 11, 30))
    conn.cursor.assert_not_called()


def test_scoped_aggregates_null_decimal_and_no_aso():
    cursor = cursor_with_results()
    report = module.collect(SimpleNamespace(cursor=lambda: cursor), SimpleNamespace(collect=lambda _: evidence()), company=6, day=date(2026, 11, 30))
    assert report['empregados']['situacao_ausente'] == 1
    assert report['empregados']['situacao_multipla'] == 1
    assert report['empregados']['situacao_desconhecida'] == 1
    assert report['ferias']['dias_gozados'] == '120.500'
    assert report['situacoes_periodos'][0]['dias_gozados'] is None
    assert report['ferias']['empregados_com_periodos'] == 2
    for call in cursor.execute.call_args_list:
        sql, params = call.args
        assert 6 in params and 'atestados' not in sql.lower()
    assert 'WHERE e.codi_emp = ?' in module.BASE
    assert 'e.duplicidade=1 AND e.caminho=1' in module.VACATIONS_SQL
    cursor.close.assert_called_once()


def test_no_vacations_and_all_unknown_are_preserved():
    cursor = Mock()
    cursor.fetchmany.side_effect = [[(1,)], [(2, 0, 0, 0, 2, 1, 1, 0, 1, 0, 2, 0, 2)],
                                    [(99, 1)], [(0, 0, 0, 0, None, None, 0, 0)], []]
    report = module.collect(SimpleNamespace(cursor=lambda: cursor), SimpleNamespace(collect=lambda _: evidence()), company=6, day=date(2026, 11, 30))
    assert report['empregados']['situacao_desconhecida'] == 1
    assert report['ferias']['periodos'] == 0
    assert report['ferias']['dias_gozados'] is None


def test_sql_failure_closes_cursor_without_returning_report():
    cursor = Mock()
    cursor.execute.side_effect = RuntimeError('segredo')
    with pytest.raises(RuntimeError):
        module.collect(SimpleNamespace(cursor=lambda: cursor), SimpleNamespace(collect=lambda _: evidence()), company=6, day=date(2026, 11, 30))
    cursor.close.assert_called_once()


def test_primary_key_unconfirmed_blocks_queries():
    metadata = evidence()
    metadata['tabelas']['fofiliais']['chave_primaria_candidata'] = 'INCONCLUSIVO'
    conn = SimpleNamespace(cursor=Mock())
    with pytest.raises(ValueError):
        module.collect(conn, SimpleNamespace(collect=lambda _: metadata), company=6, day=date(2026, 11, 30))
    conn.cursor.assert_not_called()


@pytest.mark.parametrize('field,value', [('empresa', 7), ('interpretacao', 'CONFIRMADA'), ('extra', 'segredo')])
def test_report_rejects_unexpected_fields_or_scope(field, value):
    cursor = cursor_with_results()
    report = module.collect(SimpleNamespace(cursor=lambda: cursor), SimpleNamespace(collect=lambda _: evidence()), company=6, day=date(2026, 11, 30))
    report[field] = value
    with pytest.raises(ValueError):
        module.validate(report, 6, date(2026, 11, 30))


def test_worker_sanitizes_errors_and_calls_guard(monkeypatch, capsys):
    values = {'mode': 'diagnosticar-empresa', 'server': 'server', 'database': 'db',
              'file_identity': r'C:\fixture.db', 'uid': 'EXTERNO', 'pwd': 'segredo',
              'empresa': '6', 'data_base': '2026-11-30'}
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(values).encode())))
    monkeypatch.setattr(supervisor, '_load_company_functional', lambda: module)
    guard = Mock(side_effect=RuntimeError('segredo privado'))
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: SimpleNamespace(run_shmem=guard))
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=Mock()))
    assert supervisor._worker() == 2
    guard.assert_called_once()
    out = capsys.readouterr()
    assert 'segredo' not in out.out + out.err and 'privado' not in out.out + out.err


def test_parent_rejects_invalid_scope_before_prompt(monkeypatch):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    prompt = Mock()
    monkeypatch.setattr(supervisor.getpass, 'getpass', prompt)
    assert supervisor.main(['--execucao-autorizada', '--modo', 'diagnosticar-empresa', '--empresa', '0', '--data-base', '2026-11-30']) == 2
    prompt.assert_not_called()


def test_synthetic_join_counts_missing_duplicate_and_company_scope():
    conn = sqlite3.connect(':memory:')
    conn.execute("ATTACH DATABASE ':memory:' AS bethadba")
    conn.executescript('''
       CREATE TABLE bethadba.geempre(codi_emp INTEGER);
       CREATE TABLE bethadba.fofiliais(codi_emp INTEGER, i_filiais INTEGER);
       CREATE TABLE bethadba.foempregados(codi_emp INTEGER, i_empregados INTEGER, i_filiais INTEGER, admissao TEXT);
       CREATE TABLE bethadba.foafastamentos(codi_emp INTEGER, i_empregados INTEGER, i_afastamentos INTEGER, data_real TEXT, data_fim TEXT);
       CREATE TABLE bethadba.foferias_aquisitivos(codi_emp INTEGER, i_empregados INTEGER, situacao INTEGER, dias_gozados NUMERIC);
       INSERT INTO bethadba.geempre VALUES (6), (7);
       INSERT INTO bethadba.fofiliais VALUES (6,1),(6,3),(6,3),(7,1);
       INSERT INTO bethadba.foempregados VALUES
         (6,1,1,'2020-01-01'), (6,2,2,'2020-01-01'), (6,3,3,'2020-01-01'),
         (6,4,1,'2020-01-01'), (6,4,1,'2020-01-01'), (7,1,1,'2020-01-01');
       INSERT INTO bethadba.foafastamentos VALUES (6,1,1,'2020-01-01',NULL),(7,1,1,'2020-01-01',NULL);
       INSERT INTO bethadba.foferias_aquisitivos VALUES (6,1,2,30),(6,1,2,30),(7,1,2,100);
    ''')
    day = '2026-11-30'
    params = (day, day, day, day, 6)
    row = conn.execute(module.EMPLOYEES_SQL, params + (day,)).fetchone()
    assert row[:5] == (5, 2, 1, 1, 5)
    assert row[9] == 1
    assert row[-3:] == (4, 1, 1)
    vacation = conn.execute(module.VACATIONS_SQL, params + (6,)).fetchone()
    assert vacation == (1, 1, 2, 2, 60, 60, 0, 0)
    conn.close()


@pytest.mark.parametrize('field,value', [('periodos', 8), ('dias_nulos', 2), ('dias_gozados', '120.501'), ('trabalhando_com_periodos', 3)])
def test_inconsistent_aggregates_are_rejected(field, value):
    cursor = cursor_with_results()
    report = module.collect(SimpleNamespace(cursor=lambda: cursor), SimpleNamespace(collect=lambda _: evidence()), company=6, day=date(2026, 11, 30))
    report['ferias'][field] = value
    with pytest.raises(ValueError):
        module.validate(report, 6, date(2026, 11, 30))
