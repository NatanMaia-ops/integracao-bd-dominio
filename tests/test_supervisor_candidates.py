import importlib.util
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_verify_sqlanywhere17_metadata import Connection, module as verifier
from test_select_homologation_candidates import evidence

path = Path(__file__).resolve().parents[1] / 'scripts' / 'supervise_sqlanywhere17_metadata.py'
spec = importlib.util.spec_from_file_location('candidate_supervisor', path)
supervisor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(supervisor)


def test_parent_validates_output_and_arguments(monkeypatch, capsys):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda _: 'fixture_secret')
    report = {'candidatas': [{'codi_emp': 101, 'com_admissao': 4, 'com_aso': 2, 'com_ferias': 1}]}
    send = Mock(return_value={'motivo': 'concluido', 'exit_code': 0, 'output': json.dumps(report).encode()})
    monkeypatch.setattr(supervisor, 'supervise', send)
    args = ['--execucao-autorizada', '--modo', 'selecionar-candidatas', '--data-base', '2026-11-28']
    assert supervisor.main(args) == 0
    out = capsys.readouterr()
    assert json.loads(out.out) == report and 'fixture_secret' not in out.out + out.err
    payload = json.loads(send.call_args.args[1])
    assert payload['mode'] == 'selecionar-candidatas' and payload['apos'] == '0'
    send.reset_mock()
    assert supervisor.main(args[:-1] + ['invalid']) == 2
    send.assert_not_called()
    report['candidatas'][0]['nome'] = 'dado proibido'
    send.return_value['output'] = json.dumps(report).encode()
    assert supervisor.main(args) == 2
    assert 'dado proibido' not in capsys.readouterr().out


def test_worker_success_publishes_only_after_cleanup(monkeypatch, capsys):
    connection = Connection()
    connection.identity = ('engine', 'banco', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    candidate = supervisor._load_candidates()
    result = {'candidatas': [{'codi_emp': 101, 'com_admissao': 4, 'com_aso': 2, 'com_ferias': 1}]}
    collect = Mock(return_value=result)
    monkeypatch.setattr(candidate, 'collect', collect)
    monkeypatch.setattr(supervisor, '_load_candidates', lambda: candidate)
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: verifier)
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=lambda *_a, **_k: connection))
    values = {'mode': 'selecionar-candidatas', 'server': 'engine', 'database': 'banco',
              'file_identity': r'C:\dados\base.db', 'uid': 'EXTERNO', 'pwd': 'fixture_secret',
              'apos': '0', 'data_base': '2026-11-28'}
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(values).encode())))
    assert supervisor._worker() == 0
    assert connection.rolled_back and connection.closed
    collect.assert_called_once()
    assert json.loads(capsys.readouterr().out) == result


@pytest.mark.parametrize('failure', ['identity', 'relationship', 'timeout', 'query', 'rollback', 'close'])
def test_worker_fails_closed(monkeypatch, capsys, failure):
    connection = Connection()
    connection.identity = ('wrong' if failure == 'identity' else 'engine', 'banco', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    if failure == 'timeout':
        connection.timeout_row = ('0',)
    if failure in ('rollback', 'close'):
        setattr(connection, failure, Mock(side_effect=RuntimeError('fixture_secret')))
    metadata = evidence()
    if failure == 'relationship':
        metadata['relacionamentos']['empregado_filial'] = 'INCONCLUSIVO'
    monkeypatch.setattr(verifier, 'collect', lambda _: metadata)
    candidate = supervisor._load_candidates()
    if failure in ('query', 'rollback', 'close'):
        monkeypatch.setattr(candidate, 'collect', Mock(side_effect=RuntimeError('fixture_secret')) if failure == 'query' else lambda *_a, **_k: {'candidatas': []})
    monkeypatch.setattr(supervisor, '_load_candidates', lambda: candidate)
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: verifier)
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=lambda *_a, **_k: connection))
    values = {'mode': 'selecionar-candidatas', 'server': 'engine', 'database': 'banco',
              'file_identity': r'C:\dados\base.db', 'uid': 'EXTERNO', 'pwd': 'fixture_secret',
              'apos': '0', 'data_base': '2026-11-28'}
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(values).encode())))
    assert supervisor._worker() == 2
    out = capsys.readouterr()
    assert 'fixture_secret' not in out.out + out.err and 'candidatas' not in out.out
    if failure != 'rollback':
        assert connection.rolled_back
    if failure != 'close':
        assert connection.closed
