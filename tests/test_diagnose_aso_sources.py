"""Testes sintéticos para o confronto agregado das fontes de ASO."""
import importlib.util
import io
import sqlite3
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock
from pathlib import Path

import pytest
from test_verify_sqlanywhere17_metadata import Connection, module as verifier


ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / 'scripts' / 'diagnose_aso_sources.py'


def load():
    spec = importlib.util.spec_from_file_location('diagnose_aso_sources', PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_scope_is_fixed_before_any_connection():
    module = load()
    assert module.inputs('6', '2026-11-30') == (6, '2026-11-30')
    for company, day in [('7', '2026-11-30'), ('6', '2026-11-29'), ('06', '2026-11-30'), (6, '2026-11-30')]:
        with pytest.raises(ValueError):
            module.inputs(company, day)


def test_one_fixed_parameterized_statement_reports_empty_sources():
    module = load()
    db = sqlite3.connect(':memory:')
    db.execute("ATTACH DATABASE ':memory:' AS bethadba")
    db.executescript('''
      CREATE TABLE bethadba.geempre(codi_emp INTEGER);
      CREATE TABLE bethadba.fofiliais(codi_emp INTEGER, i_filiais INTEGER);
      CREATE TABLE bethadba.foempregados(codi_emp INTEGER, i_empregados INTEGER, i_filiais INTEGER, admissao TEXT);
      CREATE TABLE bethadba.foafastamentos(codi_emp INTEGER, i_empregados INTEGER, i_afastamentos INTEGER, data_real TEXT, data_fim TEXT);
      CREATE TABLE bethadba.foempregados_atestados_ocupacionais(codi_emp INTEGER, i_empregados INTEGER, i_atestado_ocupacional INTEGER, data TEXT, tipo INTEGER, data_vencimento TEXT);
      CREATE TABLE bethadba.fomonitoramento_saude_trabalhador(codi_emp INTEGER, i_empregados INTEGER, sequencial INTEGER, data_aso TEXT, tipo_aso INTEGER, vencimento_aso TEXT);
      INSERT INTO bethadba.geempre VALUES (6);
    ''')
    # SQLite's DATE cast has different semantics. The only adaptation concerns
    # parameter typing and does not establish SQL Anywhere compatibility.
    query = module.QUERY.replace('CAST(? AS DATE)', '?')
    rows = db.execute(query, (6, '2026-11-30')).fetchall()
    report = module.parse(rows)
    assert report['fontes']['atestado_ocupacional']['linhas'] == 0
    assert report['fontes']['monitoramento_saude']['linhas'] == 0
    assert report['consistencia_transacional'] == 'NAO_VERIFICADA'
    db.close()


def synthetic_db():
    db = sqlite3.connect(':memory:')
    db.execute("ATTACH DATABASE ':memory:' AS bethadba")
    db.executescript('''
      CREATE TABLE bethadba.geempre(codi_emp INTEGER);
      CREATE TABLE bethadba.fofiliais(codi_emp INTEGER, i_filiais INTEGER);
      CREATE TABLE bethadba.foempregados(codi_emp INTEGER, i_empregados INTEGER, i_filiais INTEGER, admissao TEXT);
      CREATE TABLE bethadba.foafastamentos(codi_emp INTEGER, i_empregados INTEGER, i_afastamentos INTEGER, data_real TEXT, data_fim TEXT);
      CREATE TABLE bethadba.foempregados_atestados_ocupacionais(codi_emp INTEGER, i_empregados INTEGER, i_atestado_ocupacional INTEGER, data TEXT, tipo INTEGER, data_vencimento TEXT);
      CREATE TABLE bethadba.fomonitoramento_saude_trabalhador(codi_emp INTEGER, i_empregados INTEGER, sequencial INTEGER, data_aso TEXT, tipo_aso INTEGER, vencimento_aso TEXT);
      INSERT INTO bethadba.geempre VALUES (6),(7);
      INSERT INTO bethadba.fofiliais VALUES (6,1),(7,1);
    ''')
    return db


def run_synthetic(db):
    module = load()
    return module.parse(db.execute(module.QUERY.replace('CAST(? AS DATE)', '?'), (6, '2026-11-30')).fetchall())


def test_five_workers_nine_records_and_no_individual_correspondence():
    db = synthetic_db()
    for employee in range(1, 6):
        db.execute("INSERT INTO bethadba.foempregados VALUES (6,?,1,'2020-01-01')", (employee,))
        db.execute("INSERT INTO bethadba.foafastamentos VALUES (6,?,1,'2020-01-01',NULL)", (employee,))
        db.execute("INSERT INTO bethadba.fomonitoramento_saude_trabalhador VALUES (6,?,1,'2025-01-01',10,NULL)", (employee,))
        if employee <= 4:
            db.execute("INSERT INTO bethadba.fomonitoramento_saude_trabalhador VALUES (6,?,2,'2026-01-01',20,'2025-12-31')", (employee,))
    report = run_synthetic(db)
    b = report['fontes']['monitoramento_saude']
    assert (b['trabalhando_com_aso'], b['trabalhando_asos'], b['vencimento_nulo'], b['vencimento_anterior']) == (5, 9, 5, 4)
    assert report['comparacao_referencia_visual']['monitoramento_saude']['frequencias_5_4'] == 'COMPATIVEL'
    assert report['correspondencia_semantica'] == 'INCONCLUSIVA'
    assert report['comparacao_fontes'] == {'ambas':0, 'somente_a':0, 'somente_b':5, 'nenhuma':0}
    db.close()


def test_duplicate_employee_with_one_invalid_branch_is_ambiguous():
    db = synthetic_db()
    db.executescript('''
      INSERT INTO bethadba.foempregados VALUES (6,1,1,'2020-01-01'),(6,1,99,'2020-01-01');
      INSERT INTO bethadba.foempregados_atestados_ocupacionais VALUES (6,1,1,'2020-01-01',1,NULL);
    ''')
    report = run_synthetic(db)
    assert report['fontes']['atestado_ocupacional']['vinculo_multiplo'] == 1
    assert report['fontes']['atestado_ocupacional']['vinculo_valido'] == 0
    db.close()


def test_same_nine_records_can_cover_different_workers():
    db = synthetic_db()
    for employee in range(1, 6):
        db.execute("INSERT INTO bethadba.foempregados VALUES (6,?,1,'2020-01-01')", (employee,))
        db.execute("INSERT INTO bethadba.foafastamentos VALUES (6,?,1,'2020-01-01',NULL)", (employee,))
    for index in range(9):
        db.execute("INSERT INTO bethadba.fomonitoramento_saude_trabalhador VALUES (6,?,?, '2025-01-01', ?, NULL)", (1 + index % 4, index, 10 if index < 5 else 20))
    report = run_synthetic(db)
    b = report['fontes']['monitoramento_saude']
    assert b['trabalhando_asos'] == 9 and b['trabalhando_com_aso'] == 4
    assert report['comparacao_referencia_visual']['monitoramento_saude']['empregados_5'] == 'DIVERGENTE'
    assert report['correspondencia_semantica'] == 'INCONCLUSIVA'
    db.close()


def test_future_admission_future_records_duplication_and_cross_company():
    db = synthetic_db()
    db.executescript('''
      INSERT INTO bethadba.foempregados VALUES (6,1,1,'2020-01-01'),(6,2,1,'2027-01-01'),(7,1,1,'2020-01-01');
      INSERT INTO bethadba.foafastamentos VALUES (6,1,1,'2020-01-01',NULL),(6,2,1,'2020-01-01',NULL),(7,1,1,'2020-01-01',NULL);
      INSERT INTO bethadba.foempregados_atestados_ocupacionais VALUES
        (6,1,1,'2025-01-01',3,NULL),(6,1,1,'2025-01-01',3,NULL),
        (6,2,2,'2025-01-01',3,NULL),(6,1,3,'2027-01-01',3,NULL),
        (6,99,4,NULL,3,NULL),(7,1,5,'2025-01-01',3,NULL);
    ''')
    report = run_synthetic(db)
    a = report['fontes']['atestado_ocupacional']
    assert (a['linhas'], a['identidades'], a['identidades_duplicadas'], a['linhas_excedentes']) == (5, 4, 1, 1)
    assert (a['data_ate'], a['data_futura'], a['data_ausente']) == (3, 1, 1)
    assert (a['vinculo_valido'], a['vinculo_ausente']) == (4, 1)
    assert (a['trabalhando_com_aso'], a['trabalhando_asos']) == (1, 2)
    db.close()


def test_collector_executes_one_statement_with_fixed_bound_parameters():
    module = load()
    cursor = Mock()
    cursor.fetchmany.return_value = []
    with pytest.raises(ValueError):
        module.collect(SimpleNamespace(cursor=lambda: cursor))
    cursor.execute.assert_called_once()
    sql, params = cursor.execute.call_args.args
    assert sql == module.QUERY and len(params) == 2 and params[0] == 6
    assert sql.count(';') == 0
    assert 'foempregados_atestados_ocupacionais' in sql.lower()
    assert 'fomonitoramento_saude_trabalhador' in sql.lower()
    assert all(word not in sql.lower() for word in ('resultado', 'cpf', 'matricula', 'medico', 'observacao'))
    # The SQL UNION must not infer short CHAR widths from the first literal.
    assert "CAST('universo' AS VARCHAR(32))" in sql
    assert "CAST('empresa_linhas' AS VARCHAR(64))" in sql
    cursor.close.assert_called_once()


def test_invalid_contract_never_emits_raw_values():
    db = synthetic_db()
    report = run_synthetic(db)
    module = load()
    report['extra'] = 'marcador_sensivel'
    with pytest.raises(ValueError) as err:
        module.validate(report)
    assert 'marcador_sensivel' not in str(err.value)
    db.close()


def test_parent_rejects_out_of_scope_before_prompt(monkeypatch):
    spec = importlib.util.spec_from_file_location('aso_supervisor', ROOT / 'scripts' / 'supervise_sqlanywhere17_metadata.py')
    supervisor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(supervisor)
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    prompt = Mock()
    monkeypatch.setattr(supervisor.getpass, 'getpass', prompt)
    args = ['--execucao-autorizada', '--modo', 'diagnosticar-fontes-aso', '--empresa', '7', '--data-base', '2026-11-30']
    assert supervisor.main(args) == 2
    prompt.assert_not_called()


def test_null_type_is_not_a_compatible_code_distribution():
    db = synthetic_db()
    db.execute("INSERT INTO bethadba.foempregados VALUES (6,1,1,'2020-01-01')")
    db.execute("INSERT INTO bethadba.foafastamentos VALUES (6,1,1,'2020-01-01',NULL)")
    for index in range(9):
        db.execute("INSERT INTO bethadba.fomonitoramento_saude_trabalhador VALUES (6,1,?,'2025-01-01',?,NULL)", (index, None if index < 5 else 20))
    report = run_synthetic(db)
    assert report['comparacao_referencia_visual']['monitoramento_saude']['frequencias_5_4'] == 'INCONCLUSIVA'
    db.close()


@pytest.mark.parametrize('scenario', ['sucesso','identidade','protocolo','conexao','coletor','rollback','fechamento'])
def test_new_worker_guards_cleanup_and_sanitization(monkeypatch, capsys, scenario):
    spec = importlib.util.spec_from_file_location('aso_supervisor', ROOT / 'scripts' / 'supervise_sqlanywhere17_metadata.py')
    supervisor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(supervisor)
    module = load()
    db = synthetic_db()
    report = run_synthetic(db)
    db.close()
    connection = Connection()
    connection.identity = ('engine','db',r'C:\dados\base.db','EXTERNO','SharedMemory')
    if scenario == 'identidade': connection.identity = ('outro','db',r'C:\dados\base.db','EXTERNO','SharedMemory')
    if scenario == 'protocolo': connection.identity = ('engine','db',r'C:\dados\base.db','EXTERNO','TCPIP')
    cleanup = []
    def rollback():
        cleanup.append('rollback')
        if scenario == 'rollback': raise RuntimeError('marcador_bruto')
    def close():
        cleanup.append('close')
        if scenario == 'fechamento': raise RuntimeError('marcador_bruto')
    connection.rollback, connection.close = rollback, close
    collector = Mock(return_value=report)
    if scenario == 'coletor': collector.side_effect = RuntimeError('marcador_bruto')
    monkeypatch.setattr(module, 'collect', collector)
    monkeypatch.setattr(supervisor, '_load_aso_sources', lambda: module)
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: verifier)
    def connect(*_a, **_k):
        if scenario == 'conexao': raise RuntimeError('marcador_bruto')
        return connection
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=connect))
    payload = {'mode':'diagnosticar-fontes-aso','server':'engine','database':'db','file_identity':r'C:\dados\base.db',
               'uid':'EXTERNO','pwd':'senha_sintetica','empresa':'6','data_base':'2026-11-30'}
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    assert supervisor._worker() == (0 if scenario == 'sucesso' else 2)
    out = capsys.readouterr()
    assert 'senha_sintetica' not in out.out + out.err and 'marcador_bruto' not in out.out + out.err
    if scenario == 'conexao': assert cleanup == []
    else: assert cleanup == ['rollback','close'] and all(cursor.closed for cursor in connection.cursors)
    if scenario in ('identidade','protocolo'): collector.assert_not_called()
    if scenario != 'sucesso': assert 'CONCLUIDA' not in out.out


@pytest.mark.parametrize('field', ['caminho_ausente', 'caminho_multiplo', 'linhas_duplicadas'])
def test_rejects_universe_counts_larger_than_employee_rows(field):
    db = synthetic_db()
    report = run_synthetic(db)
    report['universo'][field] = 1
    with pytest.raises(ValueError): load().validate(report)
    db.close()


def test_both_sources_overlap_without_matching_record_ids():
    db = synthetic_db()
    for employee in range(1, 5):
        db.execute("INSERT INTO bethadba.foempregados VALUES (6,?,1,'2020-01-01')", (employee,))
        db.execute("INSERT INTO bethadba.foafastamentos VALUES (6,?,1,'2020-01-01',NULL)", (employee,))
    for employee in (1, 2):
        db.execute("INSERT INTO bethadba.foempregados_atestados_ocupacionais VALUES (6,?,77,'2025-01-01',3,NULL)", (employee,))
    for employee in (2, 3):
        db.execute("INSERT INTO bethadba.fomonitoramento_saude_trabalhador VALUES (6,?,999,'2025-01-01',9,NULL)", (employee,))
    report = run_synthetic(db)
    assert report['comparacao_fontes'] == {'ambas':1, 'somente_a':1, 'somente_b':1, 'nenhuma':1}
    assert report['correspondencia_semantica'] == 'INCONCLUSIVA'
    db.close()


def test_absent_multiple_status_and_multiple_branch_remain_outside_working():
    db = synthetic_db()
    db.executescript('''
      INSERT INTO bethadba.fofiliais VALUES (6,2),(6,2);
      INSERT INTO bethadba.foempregados VALUES (6,1,1,'2020-01-01'),(6,2,1,'2020-01-01'),(6,3,2,'2020-01-01');
      INSERT INTO bethadba.foafastamentos VALUES (6,2,1,'2020-01-01',NULL),(6,2,8,'2020-01-01',NULL),(6,3,1,'2020-01-01',NULL);
      INSERT INTO bethadba.fomonitoramento_saude_trabalhador VALUES (6,3,1,'2025-01-01',3,NULL);
    ''')
    report = run_synthetic(db)
    assert (report['universo']['situacao_ausente'], report['universo']['situacao_multipla'], report['universo']['caminho_multiplo']) == (1, 1, 1)
    assert report['fontes']['monitoramento_saude']['vinculo_multiplo'] == 1
    assert report['universo']['trabalhando_provisorio'] == 0
    db.close()


def test_parent_accepts_fixed_scope_and_rejects_injected_output(monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location('aso_supervisor', ROOT / 'scripts' / 'supervise_sqlanywhere17_metadata.py')
    supervisor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(supervisor)
    db = synthetic_db(); report = run_synthetic(db); db.close()
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda _: 'senha_sintetica')
    runner = Mock(return_value={'motivo':'concluido','exit_code':0,'output':json.dumps(report).encode()})
    monkeypatch.setattr(supervisor, 'supervise', runner)
    args = ['--execucao-autorizada','--modo','diagnosticar-fontes-aso','--empresa','6','--data-base','2026-11-30']
    assert supervisor.main(args) == 0
    command, payload, _ = runner.call_args.args
    assert command[1:3] == ['-I','-B'] and json.loads(payload)['empresa'] == '6'
    assert 'senha_sintetica' not in capsys.readouterr().out
    report['extra'] = 'dado_sintetico'
    runner.return_value['output'] = json.dumps(report).encode()
    assert supervisor.main(args) == 2
    assert 'dado_sintetico' not in capsys.readouterr().out


def test_parent_timeout_is_sanitized(monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location('aso_supervisor', ROOT / 'scripts' / 'supervise_sqlanywhere17_metadata.py')
    supervisor = importlib.util.module_from_spec(spec); spec.loader.exec_module(supervisor)
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda _: 'senha_sintetica')
    monkeypatch.setattr(supervisor, 'supervise', lambda *_: {'motivo':'timeout'})
    assert supervisor.main(['--execucao-autorizada','--modo','diagnosticar-fontes-aso','--empresa','6','--data-base','2026-11-30']) == 2
    out = capsys.readouterr()
    assert 'timeout' in out.out and 'senha_sintetica' not in out.out + out.err


def test_rejects_inconsistent_disjoint_branch_counts_and_zero_code_group():
    db = synthetic_db()
    report = run_synthetic(db)
    report['universo']['caminho_ausente'] = 1
    with pytest.raises(ValueError): load().validate(report)
    report = run_synthetic(db)
    report['fontes']['monitoramento_saude']['tipos'] = [{'codigo':1, 'quantidade':0}]
    with pytest.raises(ValueError): load().validate(report)
    db.close()


@pytest.mark.parametrize('mutation', ['bool', 'duplicado', 'intersessao', 'limite', 'datas'])
def test_contract_rejects_invalid_counts_or_groups(mutation):
    db = synthetic_db()
    report = run_synthetic(db)
    if mutation == 'bool':
        report['universo']['linhas'] = True
    elif mutation == 'duplicado':
        report['fontes']['monitoramento_saude']['tipos'] = [{'codigo':1,'quantidade':1},{'codigo':1,'quantidade':1}]
    elif mutation == 'intersessao':
        report['comparacao_fontes']['ambas'] = 1
    elif mutation == 'limite':
        report['universo']['linhas'] = 2147483648
    else:
        report['fontes']['monitoramento_saude']['data_futura'] = 1
    with pytest.raises(ValueError): load().validate(report)
    db.close()


def test_rejects_excessive_result_rows_and_closes_cursor():
    module = load()
    cursor = Mock()
    cursor.fetchmany.return_value = [None] * (module.MAX_ROWS + 1)
    with pytest.raises(ValueError): module.collect(SimpleNamespace(cursor=lambda: cursor))
    cursor.fetchmany.assert_called_once_with(module.MAX_ROWS + 1)
    cursor.close.assert_called_once()
