"""Modo I19 bloqueado: somente entradas e conexões sintéticas."""
import importlib.util
import io
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from decimal import Decimal
from test_functional_divergence import db, collect as collect_synthetic
from test_verify_sqlanywhere17_metadata import Connection as GuardConnection, module as real_verifier

spec = importlib.util.spec_from_file_location('i19_supervisor', Path(__file__).resolve().parents[1] / 'scripts' / 'supervise_sqlanywhere17_metadata.py')
supervisor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(supervisor)

ARGS = ['--execucao-autorizada', '--modo', 'diagnosticar-divergencia-funcional', '--empresa', '6', '--data-base', '2026-11-30', '--segunda-data-base', '2026-12-01']


def test_parent_blocks_before_credentials_and_worker(monkeypatch, capsys):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    credentials = Mock(side_effect=AssertionError('credenciais'))
    worker = Mock(side_effect=AssertionError('worker'))
    monkeypatch.setattr(supervisor.getpass, 'getpass', credentials)
    monkeypatch.setattr(supervisor, 'supervise', worker)
    assert supervisor.main(ARGS) == 2
    assert 'bloqueado' in capsys.readouterr().out.lower()
    credentials.assert_not_called(); worker.assert_not_called()


@pytest.mark.parametrize('first,second', [(None,'2026-12-01'),('2026-11-30',None),('2026-2-01','2026-12-01'),('2026-02-30','2026-12-01'),('2026-12-02','2026-12-01')])
def test_input_validation(first, second):
    with pytest.raises(ValueError): supervisor._divergence_inputs('6', first, second)


def test_worker_blocks_independently(monkeypatch, capsys):
    payload = {'mode':'diagnosticar-divergencia-funcional','empresa':'6','data_base':'2026-11-30','segunda_data_base':'2026-12-01', 'server':'sintetico','database':'sintetico','file_identity':'sintetico','uid':'credencial_sintetica','pwd':'segredo_sintetico'}
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    monkeypatch.setattr(supervisor, '_load_verifier', Mock(side_effect=AssertionError('conexao')))
    assert supervisor._worker() == 2
    out=capsys.readouterr()
    assert 'segredo_sintetico' not in out.out + out.err
    supervisor._load_verifier.assert_not_called()


@pytest.mark.parametrize('mutation', ['missing', 'extra', 'date', 'order'])
def test_worker_rejects_tampered_internal_contract(monkeypatch, capsys, mutation):
    payload={'mode':'diagnosticar-divergencia-funcional','empresa':'6','data_base':'2026-11-30','segunda_data_base':'2026-12-01','server':'s','database':'d','file_identity':'f','uid':'u','pwd':'secret_synthetic'}
    if mutation == 'missing': del payload['segunda_data_base']
    if mutation == 'extra': payload['extra'] = 'x'
    if mutation == 'date': payload['data_base'] = '2026-02-30'
    if mutation == 'order': payload['segunda_data_base'] = '2026-11-29'
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    verifier=Mock(side_effect=AssertionError('verifier'))
    monkeypatch.setattr(supervisor, '_load_verifier', verifier)
    assert supervisor._worker() == 2
    out=capsys.readouterr(); assert 'secret_synthetic' not in out.out + out.err
    verifier.assert_not_called()


def evidence():
    required={'geempre': ('codi_emp',), 'fofiliais': ('codi_emp','i_filiais'), 'foempregados': ('codi_emp','i_empregados','i_filiais','admissao'), 'foafastamentos': ('codi_emp','i_empregados','i_afastamentos','data_real','data_fim'), 'foferias_aquisitivos': ('codi_emp','i_empregados','i_ferias_aquisitivos','situacao','dias_gozados')}
    return {'tabelas':{name:{'estado':'CONFIRMADO','chave_primaria_candidata':'CONFIRMADO','colunas':{field:{'estado':'CONFIRMADO'} for field in fields}} for name,fields in required.items()}, 'relacionamentos':{name:'CONFIRMADO' for name in ('empregado_filial','afastamento_empregado','ferias_empregado')}}


def test_injected_dispatch_guards_and_validation(monkeypatch):
    connection=object(); guard=SimpleNamespace(collect=Mock(return_value=evidence()))
    diagnostic=SimpleNamespace(collect=Mock(return_value={'sintetico':True}),validate=Mock(return_value={'sintetico':True}))
    monkeypatch.setattr(supervisor,'_load_functional_divergence',lambda:diagnostic)
    result=supervisor._dispatch_functional_divergence(connection,guard,company=6,first='2026-11-30',second='2026-12-01')
    assert result=={'sintetico':True}
    diagnostic.collect.assert_called_once_with(connection,company=6,first='2026-11-30',second='2026-12-01')
    diagnostic.validate.assert_called_once_with(result,company=6,first='2026-11-30',second='2026-12-01')


@pytest.mark.parametrize('failure', ['metadata','relation'])
def test_injected_dispatch_rejects_failed_guards(monkeypatch, failure):
    value=evidence()
    if failure=='metadata': value['tabelas']['foempregados']['estado']='INCONCLUSIVO'
    else: value['relacionamentos']['ferias_empregado']='INCONCLUSIVO'
    loader=Mock(side_effect=AssertionError('collector'))
    monkeypatch.setattr(supervisor,'_load_functional_divergence',loader)
    with pytest.raises(ValueError): supervisor._dispatch_functional_divergence(object(),SimpleNamespace(collect=lambda _:value),company=6,first='2026-11-30',second='2026-12-01')
    loader.assert_not_called()


def test_second_date_rejected_in_other_modes(monkeypatch):
    monkeypatch.setattr(supervisor,'_hidden_console_ready',lambda:True)
    reader=Mock(side_effect=AssertionError('credenciais'))
    monkeypatch.setattr(supervisor.getpass,'getpass',reader)
    assert supervisor.main(['--execucao-autorizada','--modo','shmem','--segunda-data-base','2026-12-01']) == 2
    reader.assert_not_called()


def test_dispatch_executes_real_collector_once_with_injected_sqlite(db):
    calls=[]
    class Cursor:
        def __init__(self): self.inner=db.cursor()
        def execute(self, query, params):
            calls.append((query,params))
            return self.inner.execute(query.replace('CAST(? AS DATE)', '?'),params)
        def fetchmany(self,size):
            return [(*r[:4], Decimal(str(r[4])) if type(r[4]) is float else r[4]) for r in self.inner.fetchmany(size)]
        def close(self): self.inner.close()
    class Connection:
        def cursor(self): return Cursor()
    result=supervisor._dispatch_functional_divergence(Connection(),SimpleNamespace(collect=lambda _:evidence()),company=6,first='2026-11-30',second='2026-12-01')
    assert result['empresa']==6 and result['correspondencia_visual']=='INCONCLUSIVA'
    assert len(calls)==1 and calls[0][1][0]==6
    assert [type(x).__name__ for x in calls[0][1]] == ['int','date','date']


def test_dispatch_rejects_wrong_scope_in_result(monkeypatch):
    real=supervisor._load_functional_divergence()
    diagnostic=SimpleNamespace(collect=Mock(return_value={'empresa':7}),validate=real.validate)
    monkeypatch.setattr(supervisor,'_load_functional_divergence',lambda:diagnostic)
    with pytest.raises(ValueError): supervisor._dispatch_functional_divergence(object(),SimpleNamespace(collect=lambda _:evidence()),company=6,first='2026-11-30',second='2026-12-01')


def test_run_shmem_dispatch_and_parent_validation_are_prepared(monkeypatch):
    verifier=SimpleNamespace(run_shmem=Mock(return_value={'example':'synthetic'}))
    validation=Mock(return_value={'example':'synthetic'})
    monkeypatch.setattr(supervisor,'_validate_functional_divergence_output',validation)
    connection_factory=Mock()
    result=supervisor._run_functional_divergence(verifier,connection_factory,{'server':'synthetic'},company=6,first='2026-11-30',second='2026-12-01')
    assert result=={'example':'synthetic'}
    assert verifier.run_shmem.call_count==1 and callable(verifier.run_shmem.call_args.kwargs['_collector'])
    validation.assert_called_once_with(result,company=6,first='2026-11-30',second='2026-12-01')
    connection_factory.assert_not_called()


@pytest.mark.parametrize('fault', ['none','metadata','relation','identity','protocol','execute','timeout','fetch','contract','rollback','close','cursorclose','execute_rollback'])
def test_actual_shmem_lifecycle_with_i19(db, monkeypatch, fault, capsys):
    connection=GuardConnection()
    connection.identity=('engine','banco',r'C:\dados\base.db','EXTERNO','SharedMemory')
    if fault=='metadata': connection.missing.add(('foempregados','admissao'))
    if fault=='relation': connection.missing_fk.add('ferias_empregado')
    if fault=='identity': connection.identity=('outro','banco',r'C:\dados\base.db','EXTERNO','SharedMemory')
    if fault=='protocol': connection.identity=('engine','banco',r'C:\dados\base.db','EXTERNO','TCPIP')
    if fault in ('rollback','execute_rollback'):
        def bad_rollback(): connection.rolled_back=True; raise RuntimeError('SENHA_SENTINELA')
        connection.rollback=bad_rollback
    if fault=='close':
        def bad_close(): connection.closed=True; raise RuntimeError('SENHA_SENTINELA')
        connection.close=bad_close
    original=connection.cursor
    class FunctionalCursor:
        def __init__(self): self.inner=db.cursor(); self.closed=False; self.exec_count=0
        def execute(self, sql, params):
            self.exec_count+=1
            if fault in ('execute','execute_rollback'): raise RuntimeError('SENHA_SENTINELA NOME_SENTINELA')
            if fault=='timeout': raise TimeoutError('TEMPO_SENTINELA SENHA_SENTINELA')
            return self.inner.execute(sql.replace('CAST(? AS DATE)','?'), params)
        def fetchmany(self,size):
            if fault=='fetch': raise RuntimeError('SENHA_SENTINELA')
            if fault=='contract': return []
            return [(*r[:4], Decimal(str(r[4])) if type(r[4]) is float else r[4]) for r in self.inner.fetchmany(size)]
        def close(self):
            self.closed=True; self.inner.close()
            if fault=='cursorclose': raise RuntimeError('SENHA_SENTINELA')
    def cursor():
        if len(connection.cursors)<4: return original()
        c=FunctionalCursor(); connection.cursors.append(c); return c
    connection.cursor=cursor
    connect=Mock(return_value=connection)
    values=dict(server='engine',database='banco',file_identity=r'C:\dados\base.db',uid='EXTERNO',pwd='SENHA_SENTINELA')
    if fault=='none':
        result=supervisor._run_functional_divergence(real_verifier,connect,values,company=6,first='2026-11-30',second='2026-12-01')
        assert result['execucao']=='CONCLUIDA'
    else:
        with pytest.raises(real_verifier.ShmemFailure) as exc:
            supervisor._run_functional_divergence(real_verifier,connect,values,company=6,first='2026-11-30',second='2026-12-01')
        assert 'SENHA_SENTINELA' not in str(exc.value) and 'NOME_SENTINELA' not in str(exc.value)
        if fault=='execute_rollback': assert exc.value.code=='consulta_metadados_falhou' and 'rollback_falhou' in exc.value.cleanup
    assert connection.rolled_back and connection.closed and all(c.closed for c in connection.cursors)
    assert connection.events[:2]==['set','read']
    connect.assert_called_once(); assert connect.call_args.kwargs['timeout']==15
    assert sum(getattr(c,'exec_count',0) for c in connection.cursors) <= 1
    output=capsys.readouterr(); assert 'SENHA_SENTINELA' not in output.out+output.err


def test_protocol_roundtrip_and_rejections(db):
    report=collect_synthetic(db)
    args=dict(company=6,first='2026-11-30',second='2026-12-01')
    payload=supervisor._serialize_functional_divergence(report,**args)
    assert payload.endswith(b'\r\n') and len(payload)<=112*1024 and len(payload)<=supervisor.MAX_OUTPUT
    assert supervisor._decode_functional_divergence(payload,**args)==report
    extra=dict(report, cpf='DADO_SINTETICO')
    for bad in (b'{\r\n',payload+b'{}\r\n',payload[:-2],b'{"x":1,"x":2}\r\n',b' '*(112*1024)+b'\r\n',json.dumps(extra).encode()+b'\r\n', b'{}\r\n'):
        with pytest.raises(ValueError): supervisor._decode_functional_divergence(bad,**args)
    with pytest.raises(ValueError): supervisor._decode_functional_divergence(payload,company=7,first=args['first'],second=args['second'])
    with pytest.raises(ValueError): supervisor._decode_functional_divergence(payload,company=6,first=args['first'],second='2026-12-02')


def test_supervisor_external_timeout_terminates_job_without_result():
    class FakeJob:
        def __init__(self): self.active=1; self.terminated=0
        def assign(self, process): pass
        def counts(self): return 1,self.active
        def terminate(self): self.terminated+=1; self.active=0
        def close(self): pass
    job=FakeJob(); process=Mock(); exchanges=Mock(side_effect=subprocess.TimeoutExpired('synthetic',1))
    result=supervisor.supervise(['synthetic'],b'{"mode":"diagnosticar-divergencia-funcional"}',1,job_factory=lambda:job,popen=lambda *a,**kw:process,resume=lambda _:None,exchange=exchanges)
    assert result['motivo']=='timeout' and result['limpeza_confirmada'] and 'output' not in result
    assert job.terminated==1 and exchanges.call_count==1


def test_connection_exception_is_sanitized(capsys):
    connect=Mock(side_effect=RuntimeError('SENHA_SENTINELA NOME_SENTINELA'))
    values=dict(server='engine',database='banco',file_identity=r'C:\dados\base.db',uid='EXTERNO',pwd='SENHA_SENTINELA')
    with pytest.raises(real_verifier.ShmemFailure) as exc:
        supervisor._run_functional_divergence(real_verifier,connect,values,company=6,first='2026-11-30',second='2026-12-01')
    assert exc.value.code=='preparacao_inicial_falhou' and 'SENHA_SENTINELA' not in str(exc.value)
    assert connect.call_count==1
    output=capsys.readouterr(); assert 'SENHA_SENTINELA' not in output.out+output.err
