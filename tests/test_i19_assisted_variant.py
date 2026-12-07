"""Controles sintéticos da variante assistida, sem conexão real."""
import importlib.util
from pathlib import Path
from unittest.mock import Mock
import pytest
import io
import json
from types import SimpleNamespace

spec=importlib.util.spec_from_file_location('assisted',Path(__file__).resolve().parents[1]/'scripts'/'i19_assisted.py')
mod=importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)


def test_default_block_precedes_identity_credentials_and_worker(monkeypatch):
    identity=Mock(side_effect=AssertionError('identidade')); monkeypatch.setattr(mod,'_identity',identity)
    assert mod.main(['--execucao-autorizada'])==2
    identity.assert_not_called()


@pytest.mark.parametrize('host,sid',[('OUTRO',mod.SID),(mod.HOST,'S-1-5-21-1')])
def test_identity_rejected(host,sid):
    with pytest.raises(ValueError): mod._scope({'mode':mod.MODE,'empresa':'6','primeira':'2026-11-30','segunda':'2026-12-01','timeout':'120'},host,sid)


@pytest.mark.parametrize('field,value',[('mode','outro'),('empresa','7'),('primeira','2026-11-29'),('segunda','2026-12-02'),('timeout','121'),('extra','x')])
def test_scope_is_fixed(field,value):
    data={'mode':mod.MODE,'empresa':'6','primeira':'2026-11-30','segunda':'2026-12-01','timeout':'120'};data[field]=value
    with pytest.raises(ValueError): mod._scope(data,mod.HOST,mod.SID)


def test_valid_scope():
    mod._scope({'mode':mod.MODE,'empresa':'6','primeira':'2026-11-30','segunda':'2026-12-01','timeout':'120'},mod.HOST,mod.SID)


def test_worker_default_blocks_before_read_or_identity(monkeypatch):
    class Input:
        def read(self,*args): raise AssertionError('entrada acessada')
    output=io.BytesIO(); identity=Mock(side_effect=AssertionError('identidade'))
    monkeypatch.setattr(mod.sys,'stdin',SimpleNamespace(buffer=Input()))
    monkeypatch.setattr(mod.sys,'stdout',SimpleNamespace(buffer=output))
    monkeypatch.setattr(mod,'_identity',identity)
    assert mod._worker()==2
    identity.assert_not_called(); assert b'INCONCLUSIVO' in output.getvalue()


def test_worker_identity_and_contract_checked_before_loader(monkeypatch):
    payload={'scope':dict(mod.SCOPE),'connection':{name:'synthetic_secret' for name in mod.FIELDS}}
    payload['scope']['empresa']='7'
    output=io.BytesIO(); loader=Mock(side_effect=AssertionError('conexao'))
    monkeypatch.setattr(mod,'ACTIVE',True)
    monkeypatch.setattr(mod,'_identity',lambda:(mod.HOST,mod.SID))
    monkeypatch.setattr(mod,'_load',loader)
    monkeypatch.setattr(mod.sys,'stdin',SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    monkeypatch.setattr(mod.sys,'stdout',SimpleNamespace(buffer=output))
    assert mod._worker()==2
    loader.assert_not_called(); assert b'synthetic_secret' not in output.getvalue()


def test_confirmation_required_before_identity(monkeypatch):
    identity=Mock(side_effect=AssertionError('identidade'))
    monkeypatch.setattr(mod,'ACTIVE',True)
    monkeypatch.setattr(mod,'_identity',identity)
    assert mod.main([])==2
    identity.assert_not_called()


@pytest.mark.parametrize('flags,identity',[
    ([],('OUTRO',mod.SID)),([], (mod.HOST,'S-1-5-21-1')),
    (['--modo','outro'],(mod.HOST,mod.SID)),(['--empresa','7'],(mod.HOST,mod.SID)),
    (['--data-base','2026-11-29'],(mod.HOST,mod.SID)),(['--segunda-data-base','2026-12-02'],(mod.HOST,mod.SID)),
    (['--timeout','121'],(mod.HOST,mod.SID))])
def test_simulated_active_scope_rejected_before_credentials(monkeypatch,flags,identity):
    reader=Mock(side_effect=AssertionError('credenciais'))
    monkeypatch.setattr(mod,'ACTIVE',True); monkeypatch.setattr(mod,'_identity',lambda:identity)
    monkeypatch.setattr(mod.getpass,'getpass',reader)
    assert mod.main(['--execucao-autorizada',*flags])==2
    reader.assert_not_called()


def test_simulated_worker_dispatch_uses_fixed_scope(monkeypatch):
    payload={'scope':dict(mod.SCOPE),'connection':{name:'synthetic' for name in mod.FIELDS}}
    output=io.BytesIO(); fake_connect=Mock(side_effect=AssertionError('conexao real'))
    runner=Mock(return_value={'ok':True}); encoder=Mock(return_value=b'{"ok":true}\r\n')
    supervisor=SimpleNamespace(_run_functional_divergence=runner,_serialize_functional_divergence=encoder)
    monkeypatch.setattr(mod,'ACTIVE',True); monkeypatch.setattr(mod,'_identity',lambda:(mod.HOST,mod.SID))
    monkeypatch.setitem(__import__('sys').modules,'pyodbc',SimpleNamespace(connect=fake_connect))
    monkeypatch.setattr(mod,'_load',lambda name,filename: supervisor if name=='assisted_supervisor' else object())
    monkeypatch.setattr(mod.sys,'stdin',SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    monkeypatch.setattr(mod.sys,'stdout',SimpleNamespace(buffer=output))
    assert mod._worker()==0 and output.getvalue()==b'{"ok":true}\r\n'
    assert runner.call_args.kwargs=={'company':6,'first':'2026-11-30','second':'2026-12-01'}
    fake_connect.assert_not_called()


def test_simulated_worker_wrong_identity_rejected_before_read(monkeypatch):
    class Input:
        def read(self,*args): raise AssertionError('credenciais')
    output=io.BytesIO()
    monkeypatch.setattr(mod,'ACTIVE',True); monkeypatch.setattr(mod,'_identity',lambda:('OUTRO',mod.SID))
    monkeypatch.setattr(mod.sys,'stdin',SimpleNamespace(buffer=Input()))
    monkeypatch.setattr(mod.sys,'stdout',SimpleNamespace(buffer=output))
    assert mod._worker()==2 and b'INCONCLUSIVO' in output.getvalue()
