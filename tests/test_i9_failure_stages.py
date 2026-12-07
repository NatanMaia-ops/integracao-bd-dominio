"""Diagnóstico sintético das etapas, sem driver ou dados reais."""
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


@pytest.mark.parametrize('stage,expected', [('cursor','aso_precondicao_falhou'), ('execute','aso_execucao_sql_falhou'),
                                            ('fetch','aso_leitura_falhou'), ('parse','aso_contrato_falhou'),
                                            ('close','aso_fechamento_cursor_falhou')])
def test_worker_reports_fixed_stage_without_exposing_driver_text(monkeypatch, capsys, stage, expected):
    supervisor, sources = load('supervise_sqlanywhere17_metadata'), load('diagnose_aso_sources')
    connection = Connection()
    connection.identity = ('engine', 'banco_sintetico', r'C:\dados\base.db', 'EXTERNO', 'SharedMemory')
    initial = connection.cursor
    functional_cursor = Mock()
    if stage == 'execute': functional_cursor.execute.side_effect = RuntimeError('segredo_sql_sintetico')
    if stage == 'fetch': functional_cursor.fetchmany.side_effect = RuntimeError('segredo_sql_sintetico')
    if stage == 'parse': functional_cursor.fetchmany.return_value = []
    if stage == 'close':
        functional_cursor.fetchmany.return_value = []
        functional_cursor.close.side_effect = RuntimeError('segredo_sql_sintetico')
    def cursor():
        if len(connection.cursors) < 3: return initial()
        if stage == 'cursor': raise RuntimeError('segredo_sql_sintetico')
        return functional_cursor
    connection.cursor = cursor
    payload = {'mode':'diagnosticar-fontes-aso','server':'engine','database':'banco_sintetico','file_identity':r'C:\dados\base.db',
               'uid':'EXTERNO','pwd':'senha_sintetica','empresa':'6','data_base':'2026-11-30'}
    monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=lambda *_a, **_k: connection))
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: verifier)
    monkeypatch.setattr(supervisor, '_load_aso_sources', lambda: sources)
    assert supervisor._worker() == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out)['motivo'] == expected
    assert 'senha_sintetica' not in captured.out + captured.err
    assert 'segredo_sql_sintetico' not in captured.out + captured.err
    assert connection.rolled_back and connection.closed


@pytest.mark.parametrize('code', ['aso_precondicao_falhou', 'aso_execucao_sql_falhou',
                                   'aso_leitura_falhou', 'aso_contrato_falhou',
                                   'aso_fechamento_cursor_falhou'])
def test_parent_accepts_only_fixed_diagnostic_code(monkeypatch, capsys, code):
    supervisor = load('supervise_sqlanywhere17_metadata')
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda _: 'senha_sintetica')
    output = json.dumps({'status': 'INCONCLUSIVO', 'motivo': code}).encode()
    runner = Mock(return_value={'motivo': 'concluido', 'exit_code': 2, 'output': output})
    monkeypatch.setattr(supervisor, 'supervise', runner)
    args = ['--execucao-autorizada', '--modo', 'diagnosticar-fontes-aso',
            '--empresa', '6', '--data-base', '2026-11-30']
    assert supervisor.main(args) == 2
    result = capsys.readouterr()
    assert code in result.out
    assert 'senha_sintetica' not in result.out + result.err
    assert runner.call_count == 1
