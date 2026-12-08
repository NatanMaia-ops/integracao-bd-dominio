import re
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from integracao_bd_dominio.company_access import parse_company_access
from integracao_bd_dominio.web import create_app


@pytest.mark.parametrize("raw", [None, "", "{}", '{"a":[]}', '{"a":[true]}', '{"a":[1,1]}', '{"a":[1],"a":[2]}', '{"a":["1"]}', '[]', '{"a":[-1]}'])
def test_invalid_policy_denies_all(raw):
    assert parse_company_access(raw) == {}


def test_policy_is_per_identity():
    assert parse_company_access('{"one":[1],"two":[2]}') == {"one": frozenset({1}), "two": frozenset({2})}


@pytest.fixture
def client_factory(monkeypatch):
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "demo")
    monkeypatch.setenv("IBD_WEB_USER", "synthetic")
    monkeypatch.setenv("IBD_WEB_PASSWORD", "synthetic-password")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", "synthetic-secret-for-tests-at-least-32")

    def make(policy):
        if policy is None:
            monkeypatch.delenv("IBD_WEB_COMPANY_AUTHORIZATION", raising=False)
        else:
            monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", policy)
        return TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    return make


def login(client):
    page = client.get("/login")
    token = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    assert client.post("/login", data={"user": "synthetic", "password": "synthetic-password", "csrf": token}, follow_redirects=False).status_code == 303


def pdf_text(response):
    return " ".join(page.extract_text() for page in PdfReader(BytesIO(response.content)).pages)


@pytest.mark.parametrize("policy", [None, "", "{}", '{"synthetic":[]}', '{"synthetic":[1],"synthetic":[2]}'])
def test_missing_or_invalid_policy_never_exposes_data(client_factory, policy):
    with client_factory(policy) as client:
        assert client.get("/vacations", follow_redirects=False).status_code == 303
        login(client)
        for path in ("/", "/vacations", "/asos?company=1", "/vacations.pdf?company=1", "/asos.pdf?company=1"):
            response = client.get(path)
            content = pdf_text(response) if ".pdf" in path else response.text
            assert "Pessoa Fictícia A" not in content
            assert "Empresa Exemplo A" not in content


def test_company_policy_is_enforced_for_pages_pdf_and_dashboard(client_factory):
    with client_factory('{"synthetic":[1,99],"other":[2]}') as client:
        login(client)
        dashboard = client.get("/").text
        assert "Empresas no conjunto atual" in dashboard
        assert re.search(r"Empresas.*?<strong[^>]*>1</strong>", dashboard, re.DOTALL)
        for path in ("/vacations", "/vacations?company=1", "/asos?company=1"):
            page = client.get(path).text
            assert "Pessoa Fictícia A" in page
            assert "Empresa Exemplo B" not in page
            assert "Pessoa Fictícia B" not in page
        for path in ("/vacations?company=2", "/asos?company=2", "/vacations.pdf?company=2", "/asos.pdf?company=2", "/asos?company=99"):
            response = client.get(path)
            content = pdf_text(response) if ".pdf" in path else response.text
            assert "Pessoa Fictícia B" not in content and "Pessoa Fictícia A" not in content
        for path in ("/vacations.pdf?company=1", "/asos.pdf?company=1"):
            assert "Pessoa Fictícia A" in pdf_text(client.get(path))
        assert "Pessoa Fictícia A" not in client.get("/asos").text
