"""Verifica a invocação e o bytecode do worker, com arquivos sintéticos."""
import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / 'scripts' / 'supervise_sqlanywhere17_metadata.py'
spec = importlib.util.spec_from_file_location('bytecode_supervisor', PATH)
supervisor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(supervisor)


def test_parent_passes_isolated_and_no_bytecode_flags(monkeypatch):
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda _: 'synthetic')
    supervise = Mock(return_value={'motivo': 'timeout'})
    monkeypatch.setattr(supervisor, 'supervise', supervise)
    assert supervisor.main(['--execucao-autorizada', '--modo', 'verificar-snapshot']) == 2
    command = supervise.call_args.args[0]
    assert command == [sys.executable, '-I', '-B', str(PATH.resolve()), '--worker']


def test_worker_import_does_not_write_bytecode_in_copy(tmp_path):
    # O modo carrega o coletor funcional antes de tentar importar pyodbc.
    scripts = tmp_path / 'scripts'
    scripts.mkdir()
    for name in ('supervise_sqlanywhere17_metadata.py', 'diagnose_company_functional.py'):
        (scripts / name).write_bytes((ROOT / 'scripts' / name).read_bytes())
    before = {p.name: hashlib.sha256(p.read_bytes()).digest() for p in scripts.iterdir()}
    payload = {'mode': 'diagnosticar-ferias', 'server': 'synthetic', 'database': 'synthetic',
               'file_identity': r'C:\synthetic.db', 'uid': 'EXTERNO', 'pwd': 'synthetic',
               'empresa': '6', 'data_base': '2026-11-30'}
    result = subprocess.run([sys.executable, '-I', '-B', str(scripts / PATH.name), '--worker'],
                            input=json.dumps(payload).encode(), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=15, check=False)
    assert result.returncode == 2
    assert not list(tmp_path.rglob('*.pyc'))
    assert not list(tmp_path.rglob('__pycache__'))
    assert before == {p.name: hashlib.sha256(p.read_bytes()).digest() for p in scripts.iterdir()}
