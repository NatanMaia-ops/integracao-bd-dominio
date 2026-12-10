"""Validação sintética do SQLite recebido no laboratório HTTPS."""
import re
from fastapi.testclient import TestClient
from integracao_bd_dominio.snapshots import import_snapshot, load_snapshot
from integracao_bd_dominio.web import create_app
from test_functional_consistency import sign_in, pdf_text
from test_snapshot_v3_contract import v3


def test_imported_snapshot_dashboard_and_pdfs(monkeypatch, tmp_path):
    database = tmp_path / 'panel.sqlite3'
    expected = v3.__wrapped__()
    assert import_snapshot(database, expected, allow_v3=True)
    value = load_snapshot(database, allow_v3=True)
    assert {k: value[k] for k in expected} == expected
    monkeypatch.setenv('IBD_WEB_ENV', 'development')
    monkeypatch.setenv('IBD_WEB_USER', 'usuario_sintetico')
    monkeypatch.setenv('IBD_WEB_PASSWORD', 'senha_sintetica')
    monkeypatch.setenv('IBD_WEB_SESSION_SECRET', 'segredo_sintetico_longo_para_testes_123456789')
    monkeypatch.setenv('IBD_WEB_COMPANY_AUTHORIZATION', '{"usuario_sintetico":[1]}')
    monkeypatch.setenv('IBD_WEB_DATA_MODE', 'persistent')
    monkeypatch.setenv('IBD_SQLITE_PATH', str(database))
    monkeypatch.setenv('IBD_ALLOW_SNAPSHOT_V3', 'yes')
    client = TestClient(create_app(), base_url='http://127.0.0.1', client=('127.0.0.1', 50000))
    sign_in(client)
    page = client.get('/?company=1')
    assert page.status_code == 200
    assert re.search(r'Última importação local</span>\s*<strong[^>]*>\d{2}/\d{2}/\d{4}', page.text)
    assert 'ASOs vencidos' in page.text
    for route in ('vacations', 'asos'):
        page = client.get('/' + route, params={'company': 1})
        text = pdf_text(client.get('/' + route + '.pdf', params={'company': 1}))
        assert page.status_code == 200 and '<span class="cell-strong">A</span>' in page.text
        assert re.search(r'\bA\b', text)
        forbidden = pdf_text(client.get('/' + route + '.pdf', params={'company': 2}))
        assert not re.search(r'\bB\b', forbidden)
    client.close()
