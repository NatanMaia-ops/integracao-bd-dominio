import re

import pytest
from fastapi.testclient import TestClient

from integracao_bd_dominio.demo_data import DemoSource
from integracao_bd_dominio.web import aso_status, create_app, vacation_status


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("IBD_WEB_USER", "demo_teste")
    monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", '{"demo_teste":[1,2]}')
    monkeypatch.setenv("IBD_WEB_PASSWORD", "senha_sintetica_forte")
    monkeypatch.setenv(
        "IBD_WEB_SESSION_SECRET", "chave_sintetica_de_teste_com_mais_de_32_caracteres"
    )
    return TestClient(
        create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)
    )


def sign_in(client):
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(
        1
    )
    return client.post(
        "/login",
        data={"user": "demo_teste", "password": "senha_sintetica_forte", "csrf": token},
        follow_redirects=False,
    )


def test_requires_configuration(monkeypatch):
    for name in ("IBD_WEB_USER", "IBD_WEB_PASSWORD", "IBD_WEB_SESSION_SECRET"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(RuntimeError):
        create_app()


@pytest.mark.parametrize("path", ["/", "/vacations", "/asos"])
def test_reports_require_login(client, path):
    response = client.get(path, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_login_logout_and_csrf(client):
    assert (
        client.post(
            "/login",
            data={
                "user": "demo_teste",
                "password": "senha_sintetica_forte",
                "csrf": "bad",
            },
        ).status_code
        == 403
    )
    assert sign_in(client).status_code == 303
    assert client.get("/").status_code == 200
    dashboard = client.get("/").text
    logout_token = re.search(r'name="csrf" value="([^"]+)"', dashboard).group(1)
    assert (
        client.post(
            "/logout", data={"csrf": logout_token}, follow_redirects=False
        ).status_code
        == 303
    )
    assert client.get("/", follow_redirects=False).status_code == 303


def test_invalid_password_does_not_authenticate(client):
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(
        1
    )
    response = client.post(
        "/login", data={"user": "demo_teste", "password": "errada", "csrf": token}
    )
    assert response.status_code == 401
    assert client.get("/", follow_redirects=False).status_code == 303


def test_dashboard_and_filters(client):
    sign_in(client)
    dashboard = client.get("/")
    assert "DEMONSTRAÇÃO - DADOS FICTÍCIOS" in dashboard.text
    assert "ASOs vencidos" in dashboard.text
    assert (
        client.get("/vacations?company=1&status=pr%C3%B3ximas%20do%20prazo").text.count(
            "Pessoa Fictícia A"
        )
        == 1
    )
    assert "Pessoa Fictícia B" not in client.get("/vacations?company=1").text
    assert (
        "Pessoa Fictícia C"
        in client.get("/asos?company=1&type=Tipo%20fict%C3%ADcio%20Y").text
    )
    # ASO exige empresa selecionada; sem ela a listagem é vazia por contrato.
    # Na empresa 2 não há ASO elegível: B tem situação desconhecida e D, desligado.
    assert "Pessoa Fictícia D" not in client.get("/asos?company=2&status=vencido").text
    assert (
        "Nenhum ASO encontrado"
        in client.get("/asos?company=2&status=informa%C3%A7%C3%A3o%20ausente").text
    )
    assert "Pessoa Fictícia A" in client.get("/asos?company=1").text
    assert (
        "Pessoa Fictícia A"
        not in client.get("/asos?company=1&expiration_from=2099-01-01").text
    )


def test_alert_boundaries_and_unknown_status():
    from datetime import date, timedelta

    today = date(2026, 1, 1)
    assert (
        vacation_status({"deadline": today + timedelta(days=40)}, today)
        == "próximas do prazo"
    )
    assert (
        vacation_status({"deadline": today + timedelta(days=41)}, today) == "no prazo"
    )
    assert (
        aso_status(
            {"expiration": today + timedelta(days=30), "functional_status": "ativo"},
            today,
        )
        == "próximo do vencimento"
    )
    assert (
        aso_status(
            {
                "expiration": today - timedelta(days=1),
                "functional_status": "desconhecida",
            },
            today,
        )
        == "vencido"
    )
    assert (
        aso_status({"expiration": None, "functional_status": "ativo"}, today)
        == "Sem data — revisar"
    )


def test_demo_source_is_fictional():
    assert all("Fictícia" in row["employee"] for row in DemoSource().certificates())


def test_visual_shell_navigation_and_filter_links(client):
    login = client.get("/login")
    assert 'name="csrf"' in login.text
    assert "Entrar no painel" in login.text
    assert "/static/app.css" in login.text
    assert client.get("/static/app.css").status_code == 200
    sign_in(client)
    dashboard = client.get("/").text
    assert 'aria-label="Navegação principal"' in dashboard
    assert 'aria-label="Navegação móvel"' in dashboard
    assert 'aria-current="page"' in dashboard
    assert "Última importação local" in dashboard
    vacations = client.get("/vacations?company=1&status=no+prazo").text
    assert "Exportar PDF" in vacations
    assert "/vacations.pdf?company=1&amp;status=no+prazo" in vacations
    assert 'name="company"' in vacations and 'name="status"' in vacations
    asos = client.get("/asos?company=1&type=Tipo+fict%C3%ADcio+X").text
    assert "/asos.pdf?company=1&amp;type_key=" in asos
    assert "&amp;type=" not in asos
    assert 'name="expiration_from"' in asos and 'name="expiration_to"' in asos
    assert "status-badge" in client.get("/asos?company=1").text
