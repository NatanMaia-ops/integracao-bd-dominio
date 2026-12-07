"""Verificações de apresentação offline sem alterar as regras funcionais."""
from test_web import client, sign_in
from datetime import date, timedelta


def test_pages_use_local_assets_and_distinguish_empty_aso_states(client):
    sign_in(client)
    dashboard = client.get('/')
    assert 'cdn.jsdelivr.net' not in dashboard.text
    assert client.get('/asos').text.find('Selecione uma empresa para consultar') >= 0
    assert 'Nenhum resultado para os filtros' in client.get('/asos?company=1&status=filtro-inexistente').text
    assert (date.today() - timedelta(days=1)).strftime('%d/%m/%Y') in client.get('/asos?company=1').text
