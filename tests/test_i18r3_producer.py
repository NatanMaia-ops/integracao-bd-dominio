"""Produtor v3 com dados sintéticos; sem conexão externa."""
from datetime import date
import io
import json
import sqlite3
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from integracao_bd_dominio import aso, extractor
from integracao_bd_dominio.snapshots import validate_snapshot
from test_extractor import simulated
from test_i9_failure_stages import load
from test_extraction_scope import db


@pytest.mark.parametrize('source', ['atestados_ocupacionais', 'monitoramento_saude'])
def test_v3_produces_selected_source_in_memory(monkeypatch, source):
    connection, _, employees, _, certificates = simulated.__wrapped__(monkeypatch)
    employees[0].update(current_status_count=1, current_status_code=9)
    certificates[0]['id_aso_origem'] = certificates[0]['i_atestado_ocupacional']
    old_count = extractor._count
    monkeypatch.setattr(extractor, '_count', lambda conn, table, company: len(certificates) if table == 'FOMONITORAMENTO_SAUDE_TRABALHADOR' else old_count(conn, table, company))
    monkeypatch.setattr(extractor, 'list_occupational_certificates_v3', Mock(return_value=certificates))
    result=extractor.extract_snapshot(connection, approved_companies=(1,), snapshot_version=3,
                                      fonte_aso=source, reference_date=date(2026,11,30))
    assert result['fonte_aso'] == source
    assert result['certificates'][0]['fonte_aso'] == source
    assert result['certificates'][0]['id_aso_origem'] == 5
    assert result['employees'][0]['situacao_funcional'] == 'ferias'  # FUNC-01: código 9 em v3
    assert validate_snapshot(result, allow_v3=True) is result


@pytest.mark.parametrize('version,source', [(3,None), (3,'outro'), (1,'monitoramento_saude'), (2,'monitoramento_saude')])
def test_incompatible_choice_fails_before_query(version, source):
    connection=Mock()
    with pytest.raises(ValueError):
        extractor.extract_snapshot(connection, approved_companies=(1,), snapshot_version=version, fonte_aso=source)
    connection.cursor.assert_not_called()


def test_source_b_query_is_fixed_and_composite(monkeypatch):
    call=Mock(return_value=[])
    monkeypatch.setattr(aso, 'execute_query_as_dicts', call)
    aso.list_occupational_certificates_v3(object(), source='monitoramento_saude', codi_emp=4)
    sql=call.call_args.args[1].lower()
    assert 'fomonitoramento_saude_trabalhador' in sql and 'sequencial' in sql
    assert 'foempregados_atestados_ocupacionais' not in sql
    assert 'aso.codi_emp = emp.codi_emp' in sql and 'aso.i_empregados = emp.i_empregados' in sql
    assert call.call_args.args[2] == (4,)


def test_supervisor_passes_v3_source_and_date_to_worker(monkeypatch, capsys):
    supervisor = load('supervise_sqlanywhere17_metadata')
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    prompt = Mock(return_value='synthetic')
    runner = Mock(return_value={'motivo': 'concluido', 'exit_code': 0, 'output': b'{"status":"CONCLUIDO","codigo":"snapshot_v3_gravado"}'})
    monkeypatch.setattr(supervisor.getpass, 'getpass', prompt)
    monkeypatch.setattr(supervisor, 'supervise', runner)
    args = ['--execucao-autorizada','--modo','extracao-isolada','--empresa','1',
            '--data-base','2026-11-30','--contrato','json-v3','--snapshot-version','3',
            '--fonte-aso','monitoramento_saude']
    assert supervisor.main(args) == 0
    payload = json.loads(runner.call_args.args[1])
    assert (payload['snapshot_version'], payload['fonte_aso'], payload['data_base'], payload['contrato']) == ('3', 'monitoramento_saude', '2026-11-30', 'json-v3')


@pytest.mark.parametrize('version,source,contract', [('3',None,'json-v3'),('3','outro','json-v3'),
                                                      ('1','monitoramento_saude','json-v1'),('2','atestados_ocupacionais','json-v2'),
                                                      ('','atestados_ocupacionais','json-v1')])
def test_supervisor_rejects_invalid_combinations_before_worker(monkeypatch, version, source, contract):
    supervisor=load('supervise_sqlanywhere17_metadata')
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    prompt, runner=Mock(),Mock()
    monkeypatch.setattr(supervisor.getpass, 'getpass', prompt)
    monkeypatch.setattr(supervisor, 'supervise', runner)
    args=['--execucao-autorizada','--modo','extracao-isolada','--empresa','1','--data-base','2026-11-30',
          '--contrato',contract,'--snapshot-version',version]
    if source is not None: args += ['--fonte-aso',source]
    assert supervisor.main(args)==2
    prompt.assert_not_called(); runner.assert_not_called()


def test_worker_blocks_unsupported_version_before_connection(monkeypatch, capsys):
    supervisor=load('supervise_sqlanywhere17_metadata')
    payload={'mode':'extracao-isolada','server':'synthetic','database':'synthetic',
             'file_identity':'synthetic','uid':'EXTERNO','pwd':'synthetic', 'empresas':'[1]',
             'destino':'synthetic','contrato':'json-v3','data_base':'2026-11-30',
             'snapshot_version':'4','fonte_aso':'monitoramento_saude'}
    monkeypatch.setattr(supervisor.sys,'stdin',SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    connect=Mock()
    monkeypatch.setitem(sys.modules,'pyodbc',SimpleNamespace(connect=connect))
    assert supervisor._worker()==2
    assert json.loads(capsys.readouterr().out)['status']=='INCONCLUSIVO'
    connect.assert_not_called()


def _source_b_schema(db):
    db.execute('CREATE TABLE bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR (codi_emp INTEGER, i_empregados INTEGER, sequencial INTEGER, data_aso TEXT, tipo_aso INTEGER, vencimento_aso TEXT)')


def test_sqlite_synthetic_five_employees_nine_source_b(db):
    _source_b_schema(db)
    for employee in range(11,15):
        db.execute("INSERT INTO bethadba.foempregados VALUES (1,7,?,'Pessoa','M','2025-01-01')", (employee,))
        db.execute("INSERT INTO bethadba.foafastamentos VALUES (1,?,1,'2025-01-01',NULL)", (employee,))
    for employee in range(10,15):
        db.execute("INSERT INTO bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR VALUES (1,?,1,'2026-01-01',1,NULL)", (employee,))
        if employee < 14:
            db.execute("INSERT INTO bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR VALUES (1,?,2,'2026-02-01',2,'2027-01-01')", (employee,))
    statements=[]; db.set_trace_callback(statements.append)
    result=extractor.extract_snapshot(db, approved_companies=(1,), snapshot_version=3,
                                      fonte_aso='monitoramento_saude', reference_date=date(2026,11,30))
    assert len(result['employees'])==5 and len(result['certificates'])==9
    assert {r['tipo'] for r in result['certificates']} == {1,2}
    assert sum(r['data_vencimento'] is None for r in result['certificates'])==5
    assert not any('FOEMPREGADOS_ATESTADOS_OCUPACIONAIS' in sql.upper() for sql in statements)
    assert any('FOMONITORAMENTO_SAUDE_TRABALHADOR' in sql.upper() and 'COUNT(' in sql.upper() for sql in statements)


@pytest.mark.parametrize('source', ['atestados_ocupacionais','monitoramento_saude'])
def test_scope_identity_and_empty_selection(db, source):
    _source_b_schema(db)
    if source == 'monitoramento_saude':
        for company in (1,2):
            db.execute("INSERT INTO bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR VALUES (?,10,1,'2026-01-01',1,NULL)",(company,))
    result=extractor.extract_snapshot(db, approved_companies=(1,2), snapshot_version=3, fonte_aso=source, reference_date=date(2026,11,30))
    assert {(r['codi_emp'],r['i_empregados'],r['id_aso_origem']) for r in result['certificates']} == {(1,10,1),(2,10,1)}
    db.execute('DELETE FROM bethadba.' + ('FOMONITORAMENTO_SAUDE_TRABALHADOR' if source == 'monitoramento_saude' else 'FOEMPREGADOS_ATESTADOS_OCUPACIONAIS'))
    empty=extractor.extract_snapshot(db, approved_companies=(1,2), snapshot_version=3, fonte_aso=source, reference_date=date(2026,11,30))
    assert empty['fonte_aso']==source and empty['certificates']==[]


@pytest.mark.parametrize('kind', ['duplicate','orphan'])
def test_b_duplicate_or_invalid_link_fails_closed(db, kind):
    _source_b_schema(db)
    db.execute("INSERT INTO bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR VALUES (1,10,1,'2026-01-01',1,NULL)")
    db.execute("INSERT INTO bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR VALUES (1,?,1,'2026-01-01',1,NULL)", (10 if kind=='duplicate' else 999,))
    with pytest.raises(ValueError):
        extractor.extract_snapshot(db, approved_companies=(1,), snapshot_version=3, fonte_aso='monitoramento_saude', reference_date=date(2026,11,30))


def test_no_fallback_when_b_missing(db):
    with pytest.raises(sqlite3.OperationalError):
        extractor.extract_snapshot(db, approved_companies=(1,), snapshot_version=3, fonte_aso='monitoramento_saude', reference_date=date(2026,11,30))


def test_source_b_count_mismatch_rejected(db, monkeypatch):
    _source_b_schema(db)
    db.execute("INSERT INTO bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR VALUES (1,10,1,'2026-01-01',1,NULL)")
    old=extractor._count
    monkeypatch.setattr(extractor, '_count', lambda conn, table, company: old(conn,table,company)+(table=='FOMONITORAMENTO_SAUDE_TRABALHADOR'))
    with pytest.raises(ValueError, match='contagem'):
        extractor.extract_snapshot(db, approved_companies=(1,), snapshot_version=3, fonte_aso='monitoramento_saude', reference_date=date(2026,11,30))
