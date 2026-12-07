"""Filial restrita à empresa autorizada, em HTML e PDF."""

import re
from datetime import date
from io import BytesIO
from html import unescape

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from integracao_bd_dominio.demo_data import DemoSource
from integracao_bd_dominio.snapshots import validate_snapshot
from integracao_bd_dominio.stored_data import StoredSource
from integracao_bd_dominio.web import create_app
from test_f2_branch_projection import snapshot


class Source(DemoSource):
    def companies(self):
        return [{"id": 1, "name": "Empresa Alpha"}, {"id": 2, "name": "Empresa Beta"}, {"id": 3, "name": "Empresa Restrita"}]

    def rows(self):
        return [
            {"id": (company, employee, 1), "company_id": company, "branch_id": branch,
             "company": f"Empresa {company}", "employee": name, "functional_status": "ativo"}
            for company, employee, branch, name in [(1, 1, 7, "Pessoa Alpha"), (1, 2, 8, "Pessoa Gama"), (1, 3, None, "Pessoa Semfilial"), (2, 1, 7, "Pessoa Beta"), (2, 2, 9, "Pessoa Delta"), (3, 1, 7, "Pessoa Restrita")]
        ]

    def certificates(self):
        return [{**row, "type": "X", "expiration": date(2026, 1, 1)} for row in self.rows()]

    def vacations(self):
        return [{**row, "period_start": None, "period_end": None, "deadline": None, "programming": None} for row in self.rows()]


@pytest.fixture
def client(monkeypatch):
    for name, value in {"IBD_WEB_ENV": "development", "IBD_WEB_USER": "synthetic", "IBD_WEB_PASSWORD": "synthetic-password", "IBD_WEB_SESSION_SECRET": "synthetic-secret-at-least-32-bytes", "IBD_WEB_COMPANY_AUTHORIZATION": '{"synthetic":[1,2]}'}.items():
        monkeypatch.setenv(name, value)
    with TestClient(create_app(Source()), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as c:
        token = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text).group(1)
        assert c.post("/login", data={"user": "synthetic", "password": "synthetic-password", "csrf": token}, follow_redirects=False).status_code == 303
        yield c


@pytest.mark.parametrize("kind", ["asos", "vacations"])
@pytest.mark.parametrize("params,expected", [
    ({"company": 1, "branch": 7}, {"Alpha"}),
    ({"company": 1, "branch": 8}, {"Gama"}),
    ({"company": 2, "branch": 7}, {"Beta"}),
    ({"company": 1, "branch": 9}, set()),
    ({"company": 1, "branch": 999}, set()),
    ({"branch": 7}, set()),
    ({"company": 3, "branch": 7}, set()),
    ({"company": 1}, {"Alpha", "Gama", "Semfilial"}),
])
def test_html_and_pdf_company_branch_scope(client, kind, params, expected):
    html = client.get(f"/{kind}", params=params)
    pdf = client.get(f"/{kind}.pdf", params=params)
    assert html.status_code == pdf.status_code == 200
    pdf_text = " ".join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages)
    for name in ("Alpha", "Gama", "Semfilial", "Beta", "Delta", "Restrita"):
        assert (f"Pessoa {name}" in html.text) == (name in expected)
        assert (f"Pessoa {name}" in pdf_text) == (name in expected)


@pytest.mark.parametrize("kind", ["asos", "vacations"])
def test_invalid_or_duplicate_branch_and_choices(client, kind):
    assert client.get(f"/{kind}", params={"company": 1, "branch": "invalid"}).status_code == 422
    assert client.get(f"/{kind}.pdf", params={"company": 1, "branch": "invalid"}).status_code == 422
    assert client.get(f"/{kind}.pdf", params=[("company", "1"), ("branch", "7"), ("branch", "8")]).status_code == 422
    page = client.get(f"/{kind}", params={"company": 1}).text
    field = re.search(r'<select[^>]*name="branch"[^>]*>(.*?)</select>', page, re.S).group(1)
    assert 'value="7"' in field and 'value="8"' in field
    assert 'value="9"' not in field
    assert 'value="7"' not in re.search(r'<select[^>]*name="branch"[^>]*>(.*?)</select>', client.get(f"/{kind}").text, re.S).group(1)


@pytest.mark.parametrize("kind", ["asos", "vacations"])
def test_export_link_keeps_branch(client, kind):
    page = client.get(f"/{kind}", params={"company": 1, "branch": 7}).text
    url = unescape(re.search(r'href="(/' + kind + r'\.pdf\?[^"]*)"', page).group(1))
    assert "branch=7" in url
    response = client.get(url)
    text = " ".join(page.extract_text() for page in PdfReader(BytesIO(response.content)).pages)
    assert "Pessoa Alpha" in text and "Pessoa Gama" not in text and "Pessoa Beta" not in text


@pytest.mark.parametrize("version", [1, 2])
def test_v1_v2_branch_ids_remain_unchanged(version):
    data = snapshot()
    data["version"] = version
    validate_snapshot(data)
    source = StoredSource(None, snapshot=data, pinned=True)
    assert source.branch_ids(1) == {7}
    assert source.branch_ids(2) == {8}
