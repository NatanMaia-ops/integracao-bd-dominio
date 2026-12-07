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


preflight = load('verify_snapshot_availability')
supervisor = load('supervise_sqlanywhere17_metadata')


@pytest.mark.parametrize('value,expected', [(' On ', 'ON'), ('OFF', 'OFF'), ('in_transition_to_on', 'TRANSICAO'), (' IN_TRANSITION_TO_OFF ', 'TRANSICAO'), ('other', 'INDETERMINADO'), (None, 'INDETERMINADO'), (1, 'INDETERMINADO')])
def test_availability_normalization(value, expected):
    cursors = [Mock(), Mock()]
    cursors[0].fetchone.return_value = (value,)
    cursors[1].fetchone.return_value = (' Snapshot ',)
    conn = SimpleNamespace(cursor=Mock(side_effect=cursors))
    report = preflight.collect(conn)
    assert report['disponibilidade_snapshot'] == expected
    assert report['isolamento_observado'] == 'SNAPSHOT'
    assert [c.execute.call_args.args[0] for c in cursors] == list(preflight.QUERIES)
    assert all(c.close.called for c in cursors)


@pytest.mark.parametrize('value', [None, 5, 'serializable', 'snapshot extra'])
def test_unknown_isolation(value):
    cursors = [Mock(), Mock()]
    cursors[0].fetchone.return_value = ('on',)
    cursors[1].fetchone.return_value = (value,)
    assert preflight.collect(SimpleNamespace(cursor=Mock(side_effect=cursors)))['isolamento_observado'] == 'INDETERMINADO'


def test_contract_strict():
    report = {'versao':1,'execucao':'CONCLUIDA','identidade':'CONFIRMADA','disponibilidade_snapshot':'ON','isolamento_observado':'SNAPSHOT','consistencia_transacional':'NAO_VERIFICADA'}
    preflight.validate(report)
    for bad in (dict(report, extra='x'), dict(report, versao=True), dict(report, consistencia_transacional='CONFIRMADA')):
        with pytest.raises(ValueError):
            preflight.validate(bad)


@pytest.mark.parametrize('mode', ['success', 'identity', 'connect', 'query', 'rollback', 'cursor', 'close'])
def test_worker_guard_cleanup_and_sanitization(monkeypatch, capsys, mode):
    connection = Connection()
    connection.identity = ('motor_sintetico', 'db_sintetico', r'C:\dados\arquivo_sintetico.db', 'EXTERNO', 'SharedMemory')
    if mode == 'identity':
        connection.identity = ('outro_sintetico', 'db_sintetico', r'C:\dados\arquivo_sintetico.db', 'EXTERNO', 'SharedMemory')
    calls = []
    original = connection.cursor
    def cursor():
        c = original()
        base_execute = c.execute
        base_fetch = c.fetchone
        def execute(sql):
            calls.append(sql)
            if sql in preflight.QUERIES:
                if mode == 'query':
                    raise RuntimeError('driver_marcador')
                c.result = ('ON',) if sql == preflight.QUERIES[0] else ('snapshot',)
                return c
            return base_execute(sql)
        c.execute = execute
        c.fetchone = lambda: c.result if hasattr(c, 'result') else base_fetch()
        if mode == 'cursor':
            def close_cursor():
                c.closed = True
                raise RuntimeError('driver_marcador')
            c.close = close_cursor
        return c
    connection.cursor = cursor
    cleanup = []
    def rollback():
        cleanup.append('rollback')
        if mode == 'rollback': raise RuntimeError('driver_marcador')
    def close():
        cleanup.append('close')
        if mode == 'close': raise RuntimeError('driver_marcador')
    connection.rollback, connection.close = rollback, close
    def connect(*args, **kwargs):
        if mode == 'connect': raise RuntimeError('driver_marcador')
        return connection
    values = {'mode':'verificar-snapshot','server':'motor_sintetico','database':'db_sintetico','file_identity':r'C:\dados\arquivo_sintetico.db','uid':'EXTERNO','pwd':'credencial_marcador'}
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(values).encode())))
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=connect))
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: verifier)
    assert supervisor._worker() == (0 if mode == 'success' else 2)
    output = capsys.readouterr()
    for secret in ('credencial_marcador', 'driver_marcador', 'motor_sintetico', 'db_sintetico', 'arquivo_sintetico.db', 'nome_marcador', 'matricula_marcador', 'identificador_marcador', 'data_marcador'):
        assert secret not in output.out + output.err
    if mode != 'connect': assert cleanup == ['rollback', 'close']
    if mode == 'success':
        assert calls[-2:] == list(preflight.QUERIES)
        assert len(calls) == 5
    else:
        assert 'CONCLUIDA' not in output.out


@pytest.mark.parametrize('extra', [['--empresa','6'], ['--data-base','2026-01-01'], ['--apos','0'], ['--contrato','json-v1']])
def test_invalid_args_before_prompt(monkeypatch, extra):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    prompt = Mock()
    monkeypatch.setattr(supervisor.getpass, 'getpass', prompt)
    assert supervisor.main(['--execucao-autorizada','--modo','verificar-snapshot'] + extra) == 2
    prompt.assert_not_called()


def test_parent_timeout(monkeypatch, capsys):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda _: 'credencial_marcador')
    monkeypatch.setattr(supervisor, 'supervise', lambda *_: {'motivo':'timeout'})
    assert supervisor.main(['--execucao-autorizada','--modo','verificar-snapshot']) == 2
    assert 'credencial_marcador' not in capsys.readouterr().out


def test_query_error_closes_cursor():
    cursor = Mock()
    cursor.execute.side_effect = RuntimeError('mensagem_bruta_sintetica')
    with pytest.raises(RuntimeError):
        preflight.collect(SimpleNamespace(cursor=lambda: cursor))
    cursor.close.assert_called_once()


@pytest.mark.parametrize('extra', [False, True])
def test_parent_validates_preflight_output(monkeypatch, capsys, extra):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda _: 'credencial_marcador')
    report = {'versao':1, 'execucao':'CONCLUIDA', 'identidade':'CONFIRMADA', 'disponibilidade_snapshot':'OFF', 'isolamento_observado':'INDETERMINADO', 'consistencia_transacional':'NAO_VERIFICADA'}
    if extra: report['nome_marcador'] = 'matricula_marcador'
    monkeypatch.setattr(supervisor, 'supervise', lambda *_: {'motivo':'concluido', 'exit_code':0, 'output':json.dumps(report).encode()})
    assert supervisor.main(['--execucao-autorizada','--modo','verificar-snapshot']) == (2 if extra else 0)
    output = capsys.readouterr()
    for marker in ('credencial_marcador', 'nome_marcador', 'matricula_marcador'):
        assert marker not in output.out + output.err


@pytest.mark.parametrize('marker', ['nome_marcador', 'matricula_marcador', 'identificador_marcador', 'data_individual_marcador', 'mensagem_bruta_marcador'])
def test_unrecognized_raw_sensitive_value_never_appears(marker):
    cursors = [Mock(), Mock()]
    cursors[0].fetchone.return_value = (marker,)
    cursors[1].fetchone.return_value = (marker,)
    report = preflight.collect(SimpleNamespace(cursor=Mock(side_effect=cursors)))
    assert report['disponibilidade_snapshot'] == 'INDETERMINADO'
    assert report['isolamento_observado'] == 'INDETERMINADO'
    assert marker not in json.dumps(report)
