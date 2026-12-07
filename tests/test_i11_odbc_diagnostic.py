"""Synthetic diagnostics; no database connections."""
from types import SimpleNamespace
import io
import json
import sys
from unittest.mock import Mock

import pytest

from test_i9_failure_stages import load, Connection, verifier


class OdbcError(Exception):
    pass


@pytest.mark.parametrize('args,expected', [
    (('42000', 'secret synthetic (-123)'), '42000'),
    (('HYT00', 'password=synthetic (55)'), 'HYT00'),
    (('XYZ12', '42000'), 'INDISPONIVEL'),
    (('[42000] secret',), 'INDISPONIVEL'),
    (('42000 ',), 'INDISPONIVEL'),
    ((None,), 'INDISPONIVEL'),
    ((), 'INDISPONIVEL'),
])
def test_driver_state_is_closed_and_never_reads_message(args, expected):
    s = load('supervise_sqlanywhere17_metadata')
    assert s._aso_odbc_diagnostic(OdbcError(*args), SimpleNamespace(Error=OdbcError)) == {
        'sqlstate': expected, 'codigo_nativo': 'INDISPONIVEL'}


def test_unexpected_exception_not_treated_as_odbc():
    s = load('supervise_sqlanywhere17_metadata')
    assert s._aso_odbc_diagnostic(ValueError('42000'), SimpleNamespace(Error=OdbcError))['sqlstate'] == 'INDISPONIVEL'


def test_worker_reports_only_safe_state_and_cleans_up(monkeypatch, capsys):
    s, sources = load('supervise_sqlanywhere17_metadata'), load('diagnose_aso_sources')
    c = Connection()
    c.identity = ('engine', 'db', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    original_cursor = c.cursor
    sql_cursor = Mock()
    sql_cursor.execute.side_effect = OdbcError('42000', 'senha_sintetica (-123)')
    c.cursor = lambda: original_cursor() if len(c.cursors) < 3 else sql_cursor
    payload = {'mode': 'diagnosticar-fontes-aso', 'server': 'engine', 'database': 'db',
               'file_identity': r'C:\dados\base.db', 'uid': 'EXTERNO', 'pwd': 'senha_sintetica',
               'empresa': '6', 'data_base': '2026-11-30'}
    monkeypatch.setattr(s.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(Error=OdbcError, connect=lambda *_a, **_k: c))
    monkeypatch.setattr(s, '_load_verifier', lambda: verifier)
    monkeypatch.setattr(s, '_load_aso_sources', lambda: sources)
    assert s._worker() == 2
    out = capsys.readouterr()
    report = json.loads(out.out)
    assert report['motivo'] == 'aso_execucao_sql_falhou'
    assert report['odbc'] == {'sqlstate': '42000', 'codigo_nativo': 'INDISPONIVEL'}
    assert 'senha_sintetica' not in out.out + out.err and '-123' not in out.out + out.err
    assert c.rolled_back and c.closed
    sql_cursor.execute.assert_called_once()
    sql_cursor.close.assert_called_once()


@pytest.mark.parametrize('state,accepted', [('42000', True), ('secret', False)])
def test_parent_revalidates_sqlstate(monkeypatch, capsys, state, accepted):
    s = load('supervise_sqlanywhere17_metadata')
    monkeypatch.setattr(s, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(s.getpass, 'getpass', lambda _: 'senha_sintetica')
    result = {'status': 'INCONCLUSIVO', 'motivo': 'aso_execucao_sql_falhou',
              'odbc': {'sqlstate': state, 'codigo_nativo': 'INDISPONIVEL'}}
    monkeypatch.setattr(s, 'supervise', lambda *_: {'motivo': 'concluido', 'exit_code': 2, 'output': json.dumps(result).encode()})
    assert s.main(['--execucao-autorizada', '--modo', 'diagnosticar-fontes-aso', '--empresa', '6', '--data-base', '2026-11-30']) == 2
    out = capsys.readouterr()
    assert ('SQLSTATE: 42000' in out.out) is accepted
    assert 'secret' not in out.out + out.err and 'senha_sintetica' not in out.out + out.err
