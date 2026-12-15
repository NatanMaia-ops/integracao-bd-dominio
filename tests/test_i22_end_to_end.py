"""Homologação sintética I22, sem transporte nem conexões externas."""
import contextlib
import io
import json
import re
import sqlite3
import sys
from copy import deepcopy
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from integracao_bd_dominio.consistent import ConnectionObservation
from integracao_bd_dominio.snapshots import import_snapshot, load_snapshot
from integracao_bd_dominio.stored_data import StoredSource
from integracao_bd_dominio.web import create_app
from test_extraction_scope import db
from test_h044_supervised_isolated import core, supervisor, private_destination
from test_i18r3_producer import _source_b_schema
from test_functional_consistency import client_for, sign_in, pdf_text
from test_attempt_delivery import receiver, FilesystemSftp


def test_supervised_snapshot_to_application_reports(db, private_destination, tmp_path, monkeypatch, capsys, receiver):
    today = date.today()
    folder, sid, parent = private_destination
    _source_b_schema(db)
    for table in ('FOAFASTAMENTOS', 'FOFERIAS_AQUISITIVOS', 'foempregados'):
        db.execute(f'DELETE FROM bethadba.{table}')
    cases = [(1, 11, 'AtivoTeste', 1, -1), (1, 12, 'AfastadoTeste', 5, 10),
             (1, 13, 'ValidoTeste', 1, 180), (1, 14, 'SemVencimentoTeste', 1, None),
             (1, 15, 'DesligadoTeste', 8, -1), (1, 16, 'IncertoTeste', 999, -1),
             (1, 17, 'FeriasTeste', 9, -1),  # FUNC-01: código 9 (férias) segue elegível a ASO
             (2, 21, 'OutraEmpresaTeste', 1, -1)]
    for company, person, name, status, expiration in cases:
        db.execute("INSERT INTO bethadba.foempregados VALUES (?,7,?,?,'M','2025-01-01')", (company, person, name))
        db.execute("INSERT INTO bethadba.FOAFASTAMENTOS VALUES (?,?,?,'2025-01-01',NULL)", (company, person, status))
        db.execute("INSERT INTO bethadba.FOFERIAS_AQUISITIVOS VALUES (?,?,1,'2025-01-01','2025-12-31',?,30,5,0,'X')", (company, person, (today + timedelta(days=20)).isoformat()))
        db.execute("INSERT INTO bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR VALUES (?,?,1,'2025-01-01',1,?)", (company, person, None if expiration is None else (today + timedelta(days=expiration)).isoformat()))
    monkeypatch.setattr(
        core, 'observe_connection_state',
        lambda _conn: ConnectionObservation(autocommit=False, isolation_level='read committed'),
    )
    class Verifier:
        def run_shmem(self, connect, **kwargs):
            return kwargs['_collector'](db)
    monkeypatch.setattr(supervisor, '_load_isolated_core', lambda: core)
    monkeypatch.setattr(supervisor, '_load_verifier', lambda: Verifier())
    monkeypatch.setattr(supervisor, '_operational_directories', lambda: [parent / 'operacional'])
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setattr(supervisor.getpass, 'getpass', lambda prompt: str(folder) if 'Destino' in prompt else 'synthetic')
    monkeypatch.setitem(sys.modules, 'pyodbc', SimpleNamespace(connect=Mock()))
    def run_worker(command, payload, timeout):
        monkeypatch.setattr(supervisor.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(payload)))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = supervisor._worker()
        return {'motivo': 'concluido', 'exit_code': code, 'output': output.getvalue().encode()}
    monkeypatch.setattr(supervisor, 'supervise', run_worker)
    assert supervisor.main(['--execucao-autorizada', '--modo', 'extracao-isolada', '--empresa', '1', '--empresa', '2',
        '--data-base', today.isoformat(), '--contrato', 'json-v3', '--snapshot-version', '3', '--fonte-aso', 'monitoramento_saude',
        '--intervalo-passadas', '0']) == 0
    assert 'snapshot_v3_gravado' in capsys.readouterr().out
    storage = supervisor._load_private_sqlite()
    with sqlite3.connect(folder / 'homologacao.sqlite') as connection:
        identifier = connection.execute('SELECT id FROM snapshots').fetchone()[0]
    data = storage.read_private_snapshot(folder, identifier, operator_sid=sid, operational_dirs=[parent / 'operacional'], allow_v3=True)
    assert data['version'] == 3 and data['fonte_aso'] == 'monitoramento_saude'
    assert {r['nome']: r['situacao_funcional'] for r in data['employees']} == {
        'AtivoTeste': 'ativo', 'AfastadoTeste': 'afastado', 'ValidoTeste': 'ativo',
        'SemVencimentoTeste': 'ativo', 'DesligadoTeste': 'desligado',
        'IncertoTeste': 'desconhecida', 'FeriasTeste': 'ferias', 'OutraEmpresaTeste': 'ativo'}
    target = tmp_path / 'destino.sqlite'
    assert target.parent != folder
    from integracao_bd_dominio import snapshots
    delivery = tmp_path / 'delivery.json'
    delivery.write_text(json.dumps(data), encoding='utf-8')
    monkeypatch.setattr(sys, 'argv', ['importer', str(delivery), '--database', str(target)])
    monkeypatch.delenv('IBD_ALLOW_SNAPSHOT_V3', raising=False)
    with pytest.raises(SystemExit):
        snapshots.main()
    monkeypatch.setenv('IBD_ALLOW_SNAPSHOT_V3', 'yes')
    snapshots.main()
    before = load_snapshot(target, allow_v3=True)
    bad = deepcopy(data); bad['snapshot_id'] = str(uuid4()); bad['employees'].pop()
    delivery.write_text(json.dumps(bad), encoding='utf-8')
    with pytest.raises(SystemExit):
        snapshots.main()
    assert load_snapshot(target, allow_v3=True) == before
    assert storage.read_private_snapshot(folder, identifier, operator_sid=sid, operational_dirs=[parent / 'operacional'], allow_v3=True) == data
    with pytest.raises(ValueError):
        load_snapshot(target)
    client_for(monkeypatch, StoredSource(target, allow_v3=True)).close()
    monkeypatch.setenv('IBD_WEB_COMPANY_AUTHORIZATION', '{"usuario_sintetico":[1]}')
    monkeypatch.setenv('IBD_WEB_DATA_MODE', 'persistent')
    monkeypatch.setenv('IBD_SQLITE_PATH', str(target))
    monkeypatch.setenv('IBD_ALLOW_SNAPSHOT_V3', 'yes')
    client = TestClient(create_app(), base_url='http://127.0.0.1', client=('127.0.0.1', 50000))
    assert client.get('/asos.pdf', follow_redirects=False).status_code == 303
    sign_in(client)
    dashboard = client.get('/?company=1')
    assert dashboard.status_code == 200 and 'Última importação local' in dashboard.text
    assert re.search(r'Férias próximas do prazo.*?<strong[^>]*>6</strong>', dashboard.text, re.DOTALL)
    assert re.search(r'ASOs vencidos.*?<strong[^>]*>2</strong>', dashboard.text, re.DOTALL)
    assert 'Classificação funcional pendente para 1 ' in dashboard.text  # só IncertoTeste (999)
    assert re.search(r'ASOs próximos do vencimento.*?<strong[^>]*>1</strong>', dashboard.text, re.DOTALL)
    assert re.search(r'ASOs vencidos.*?<strong[^>]*>—</strong>', client.get('/').text, re.DOTALL)
    denied = client.get('/?company=2').text
    assert 'OutraEmpresaTeste' not in denied and re.search(r'ASOs vencidos.*?<strong[^>]*>—</strong>', denied, re.DOTALL)
    assert client.get('/?company=1&company=2').status_code == 422
    assert re.search(r'Última importação local</span>\s*<strong[^>]*>\d{2}/\d{2}/\d{4}', dashboard.text)
    for kind in ('asos', 'vacations'):
        html = client.get(f'/{kind}?company=1').text
        pdf = pdf_text(client.get(f'/{kind}.pdf?company=1'))
        assert 'AtivoTeste' in html and 'AtivoTeste' in pdf
        assert 'OutraEmpresaTeste' not in html and 'OutraEmpresaTeste' not in pdf
        assert 'OutraEmpresaTeste' not in client.get(f'/{kind}?company=2').text
        assert 'OutraEmpresaTeste' not in pdf_text(client.get(f'/{kind}.pdf?company=2'))
    html = client.get('/asos?company=1&status=vencido').text
    pdf = pdf_text(client.get('/asos.pdf?company=1&status=vencido'))
    assert 'AtivoTeste' in html and 'AtivoTeste' in pdf
    assert 'FeriasTeste' in html and 'FeriasTeste' in pdf  # vínculo em férias incluído
    for name in ('AfastadoTeste', 'ValidoTeste', 'DesligadoTeste', 'IncertoTeste', 'OutraEmpresaTeste'):
        assert name not in html and name not in pdf
    for status, present, absent in [('próximo do vencimento', 'AfastadoTeste', 'AtivoTeste'),
                                    ('Sem data — revisar', 'SemVencimentoTeste', 'AtivoTeste')]:
        params = {'company': 1, 'status': status}
        html = client.get('/asos', params=params).text
        pdf = pdf_text(client.get('/asos.pdf', params=params))
        assert present in html and present in pdf and absent not in html and absent not in pdf
    params = {'company': 1, 'status': 'próximas do prazo'}
    html = client.get('/vacations', params=params).text
    pdf = pdf_text(client.get('/vacations.pdf', params=params))
    for name in ('AtivoTeste', 'AfastadoTeste', 'ValidoTeste', 'SemVencimentoTeste', 'IncertoTeste', 'FeriasTeste'):
        assert name in html and name in pdf
    assert 'DesligadoTeste' not in html and 'DesligadoTeste' not in pdf
    client.close()
    from integracao_bd_dominio import sync
    inbox, transported_db = receiver
    out = tmp_path / 'sender'; out.mkdir()
    key, known = tmp_path / 'key', tmp_path / 'known'
    key.touch(); known.touch()
    transport = sync.SFTPTransport(host='lab.example', user='ibd', port=22, key_file=key,
        known_hosts=known, remote_directory='/inbox', allow_v3=True)
    monkeypatch.setattr(sync, '_require_sftp_custody', lambda: None)
    monkeypatch.setattr(sync.subprocess, 'run', FilesystemSftp(inbox))
    sync._publish_and_send(data, transport, out, allow_v3=True)
    assert sync.import_inbox(inbox, transported_db) == 1
    received = load_snapshot(transported_db, allow_v3=True)
    assert received['certificates'] == data['certificates']
    monkeypatch.setenv('IBD_SQLITE_PATH', str(transported_db))
    transported = TestClient(create_app(), base_url='http://127.0.0.1', client=('127.0.0.1', 50000))
    sign_in(transported)
    assert 'AtivoTeste' in transported.get('/asos?company=1').text
    assert 'AtivoTeste' in pdf_text(transported.get('/asos.pdf?company=1'))
    assert 'OutraEmpresaTeste' not in transported.get('/asos?company=2').text
    transported.close()


@pytest.mark.parametrize('value', ['', 'YES', 'true', '1', 'nope'])
def test_invalid_v3_setting_rejected_at_startup_and_import(value, tmp_path, monkeypatch):
    from integracao_bd_dominio import snapshots
    client_for(monkeypatch, StoredSource(tmp_path / 'unused.sqlite')).close()
    monkeypatch.setenv('IBD_WEB_DATA_MODE', 'persistent')
    monkeypatch.setenv('IBD_SQLITE_PATH', str(tmp_path / 'unused.sqlite'))
    monkeypatch.setenv('IBD_ALLOW_SNAPSHOT_V3', value)
    with pytest.raises(ValueError, match='IBD_ALLOW_SNAPSHOT_V3'):
        create_app()
    monkeypatch.setattr(sys, 'argv', ['importer', str(tmp_path / 'unused.json'), '--database', str(tmp_path / 'unused.sqlite')])
    with pytest.raises(SystemExit):
        snapshots.main()
    assert not (tmp_path / 'unused.sqlite').exists()


def test_legacy_default_startup_reads_v1_and_rejects_v3(tmp_path, monkeypatch):
    from test_functional_consistency import synthetic_snapshot
    from test_snapshot_v3_contract import v3
    legacy, modern = tmp_path / 'legacy.sqlite', tmp_path / 'modern.sqlite'
    import_snapshot(legacy, synthetic_snapshot())
    import_snapshot(modern, v3.__wrapped__(), allow_v3=True)
    client_for(monkeypatch, StoredSource(legacy)).close()
    monkeypatch.delenv('IBD_ALLOW_SNAPSHOT_V3', raising=False)
    monkeypatch.setenv('IBD_WEB_DATA_MODE', 'persistent')
    monkeypatch.setenv('IBD_SQLITE_PATH', str(legacy))
    client = TestClient(create_app(), base_url='http://127.0.0.1', client=('127.0.0.1', 50000))
    sign_in(client)
    assert client.get('/').status_code == 200
    client.close()
    monkeypatch.setenv('IBD_SQLITE_PATH', str(modern))
    client = TestClient(create_app(), base_url='http://127.0.0.1', client=('127.0.0.1', 50000))
    assert client.get('/login').status_code == 200  # PERF-01B: a página pública de login não lê o snapshot
    with pytest.raises(ValueError):  # o redirecionamento pós-login e as páginas de dados falham fechados
        sign_in(client)
    client.close()
