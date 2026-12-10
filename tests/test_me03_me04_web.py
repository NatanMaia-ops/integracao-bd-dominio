"""Testes da ME-03/ME-04: isolamento por escopo no servidor e recência por empresa na interface."""

import re
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from test_me02_sync_import import company_part, make_snapshot

from integracao_bd_dominio.snapshots import import_company_snapshot
from integracao_bd_dominio.web import create_app

NOW = datetime.now(UTC)


def part(code, **kwargs):
    """Empresa com vencimento de ASO e férias; IDs locais coincidem entre empresas."""
    rows = company_part(code, **kwargs)
    for cert in rows["certificates"]:
        cert["data_vencimento"] = (date.today() - timedelta(days=5)).isoformat()
    for vac in rows["vacations"]:
        vac["limite_para_gozo"] = (date.today() + timedelta(days=10)).isoformat()
    for emp in rows["employees"]:
        emp["situacao_funcional"] = "ativo"
    return rows


@pytest.fixture
def database(tmp_path):
    db = tmp_path / "panel.sqlite3"
    def load(parts, at):
        import_company_snapshot(db, make_snapshot(parts, at=at), authorized_companies=(1, 2, 3, 4),
                                verified_sha256=uuid4().hex * 2)
    load([part(1), part(2), part(3)], NOW - timedelta(hours=100))     # carga antiga das três
    load([part(1, name="Alfa v2"), part(3, name="Gama v2")], NOW - timedelta(hours=1))   # empresa 2 preservada
    import sqlite3
    with sqlite3.connect(db) as connection:     # a carga antiga ocorreu há ~100 h, não agora
        connection.execute("UPDATE company_state SET imported_at = ? WHERE codi_emp = 2",
                           ((NOW - timedelta(hours=99)).isoformat(),))
    return db


@pytest.fixture
def make_client(monkeypatch, database):
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "persistent")
    monkeypatch.setenv("IBD_SQLITE_PATH", str(database))
    monkeypatch.setenv("IBD_WEB_USER", "synthetic")
    monkeypatch.setenv("IBD_WEB_PASSWORD", "synthetic-password")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", "synthetic-secret-for-tests-at-least-32")

    def make(policy):
        monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", policy)
        client = TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
        token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(1)
        client.post("/login", data={"user": "synthetic", "password": "synthetic-password", "csrf": token},
                    follow_redirects=False)
        return client

    return make


def pdf_text(response):
    return " ".join(page.extract_text() for page in PdfReader(BytesIO(response.content)).pages)


def body(client, path):
    response = client.get(path)
    return pdf_text(response) if ".pdf" in path else response.text


def test_scoped_users_see_only_their_companies_on_pages_and_pdfs(make_client):
    own = make_client('{"synthetic":[1]}')
    for path in ("/vacations", "/vacations?company=1", "/asos?company=1", "/vacations.pdf?company=1", "/asos.pdf?company=1"):
        content = body(own, path)
        assert "Pessoa 1-1" in content and "Pessoa 2-1" not in content and "Pessoa 3-1" not in content, path
    for path in ("/vacations?company=2", "/asos?company=3", "/vacations.pdf?company=3", "/asos.pdf?company=2",
                 "/asos?company=2&branch=1", "/vacations?company=1&company=2"):       # AC-12
        content = body(own, path)
        assert not re.search(r"Pessoa [23]-1|Gama|Empresa 2", content), path
    assert "Empresa 2" not in own.get("/").text and "Gama" not in own.get("/").text


def test_user_with_two_companies_never_receives_the_third_in_aggregates(make_client):
    client = make_client('{"synthetic":[1,2]}')
    vacations = client.get("/vacations").text
    assert "Pessoa 1-1" in vacations and "Pessoa 2-1" in vacations and "Pessoa 3-1" not in vacations
    assert "Pessoa 3-1" not in pdf_text(client.get("/vacations.pdf"))
    assert re.search(r"Empresas.*?<strong[^>]*>2</strong>", client.get("/").text, re.DOTALL)


def test_user_without_scope_receives_no_company_data(make_client):
    client = make_client('{"someone-else":[1,2,3]}')
    for path in ("/", "/vacations", "/asos?company=1", "/vacations.pdf?company=1", "/asos.pdf?company=1"):
        assert not re.search(r"Pessoa \d-1|Alfa|Empresa 2|Gama", body(client, path)), path


def test_company_selection_is_consistent_and_identified_on_dashboard(make_client):
    client = make_client('{"synthetic":[1,2,3]}')
    page = client.get("/?company=3").text
    assert "Empresa selecionada: <strong>Gama v2 · Domínio 3</strong>" in page
    assert re.search(r"ASOs vencidos.*?<strong[^>]*>1</strong>", page, re.DOTALL)         # AC-13
    assert "Empresa selecionada:" not in client.get("/").text
    assert "Empresa selecionada:" not in client.get("/?company=9").text                    # fora do escopo


def test_stale_preserved_company_is_not_presented_as_fresh(make_client):
    client = make_client('{"synthetic":[1,2,3]}')
    page = client.get("/").text
    assert "Atualização por empresa" in page
    rows = dict(re.findall(r"<td><span class=\"cell-strong\">([^<]+)</span></td>\s*<td[^>]*>[^<]*</td>\s*<td[^>]*>[^<]*</td>\s*<td>[^<]+</td>\s*<td>([^<]+)</td>", page))
    assert rows["Alfa v2"].startswith("Atualizado") and rows["Gama v2"].startswith("Atualizado")
    assert rows["Empresa 2"].startswith("Desatualizado")                                  # AC-14
    # indicador por empresa: a preservada não herda a recência das demais
    assert "Importação local atrasada" in client.get("/?company=2").text
    assert "Importação local atrasada" not in client.get("/?company=1").text
    assert "Importação local atrasada" in client.get("/").text                            # agregado = menos atualizada
    assert "Importação local atrasada" in pdf_text(client.get("/vacations.pdf?company=2"))
    assert "Importação local atrasada" not in pdf_text(client.get("/vacations.pdf?company=1"))
    only_fresh = make_client('{"synthetic":[1,3]}')
    assert "Importação local atrasada" not in only_fresh.get("/").text


def test_valid_empty_company_is_distinct_from_stale(make_client, database):
    import_company_snapshot(database, make_snapshot([part(3, employees=0, name="Gama vazia")], at=NOW),
                            authorized_companies=(1, 2, 3), verified_sha256="9" * 64)
    page = make_client('{"synthetic":[1,2,3]}').get("/").text
    rows = dict(re.findall(r"<td><span class=\"cell-strong\">([^<]+)</span></td>\s*<td[^>]*>[^<]*</td>\s*<td[^>]*>[^<]*</td>\s*<td>[^<]+</td>\s*<td>([^<]+)</td>", page))
    assert rows["Gama vazia"] == "Atualizado · sem funcionários no estado válido"
    assert rows["Empresa 2"].startswith("Desatualizado") and "sem funcionários" not in rows["Empresa 2"]


def test_single_company_user_keeps_simple_dashboard(make_client):
    page = make_client('{"synthetic":[1]}').get("/").text
    assert "Atualização por empresa" not in page
