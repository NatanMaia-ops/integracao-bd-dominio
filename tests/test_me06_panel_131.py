"""ME-06.4: painel com as 131 empresas candidatas (códigos reais do inventário; dados 100% sintéticos)."""

import re
import secrets
import time
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from test_me02_sync_import import company_part, make_snapshot

from integracao_bd_dominio.snapshots import import_company_snapshot, load_snapshot
from integracao_bd_dominio.web import create_app

CODES = (*range(1, 99), 9996, 9999, *range(10000, 10008), *range(10051, 10060), *range(10101, 10110),
         10151, 10152, 10211, 99999, 100016)
BIG = (99999, 100016)


def part(code):
    rows = company_part(code, employees=2 if code != 6 else 4, name=f"Empresa Sintetica {code}")
    for cert in rows["certificates"]:
        cert["data_vencimento"] = (date.today() - timedelta(days=5)).isoformat()
    for vac in rows["vacations"]:
        vac["limite_para_gozo"] = (date.today() + timedelta(days=10)).isoformat()
    for emp in rows["employees"]:
        emp["situacao_funcional"] = "ativo"
    return rows


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    assert len(CODES) == 131 and len(set(CODES)) == 131 and 6 in CODES
    db = tmp_path_factory.mktemp("p131") / "panel.sqlite3"
    import_company_snapshot(db, make_snapshot([part(c) for c in CODES], at=datetime.now(UTC) - timedelta(minutes=5)),
                            authorized_companies=CODES, verified_sha256=uuid4().hex * 2)
    return db


@pytest.fixture
def make_client(monkeypatch, database):
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "persistent")
    monkeypatch.setenv("IBD_SQLITE_PATH", str(database))
    monkeypatch.setenv("IBD_WEB_USER", "synthetic")
    monkeypatch.setenv("IBD_WEB_PASSWORD", "synthetic-password")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", secrets.token_urlsafe(48))

    def make(companies):
        monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", '{"synthetic":%s}' % list(companies))
        client = TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
        token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(1)
        client.post("/login", data={"user": "synthetic", "password": "synthetic-password", "csrf": token},
                    follow_redirects=False)
        return client

    return make


def pdf_text(response):
    return " ".join(page.extract_text() for page in PdfReader(BytesIO(response.content)).pages)


def test_dashboard_lists_131_companies_with_freshness_and_selects_large_codes(make_client):
    client = make_client(CODES)
    started = time.monotonic()
    page = client.get("/")
    assert page.status_code == 200 and time.monotonic() - started < 10
    assert "131 empresas" in page.text                                                # tabela "Atualização por empresa"
    assert len(re.findall(r"Empresa Sintetica \d+</span></td>", page.text)) == 131
    assert page.text.count('<option value="') >= 131                                  # seletor com todas
    for code in (6, *BIG):
        selected = client.get(f"/?company={code}").text
        assert f"Empresa selecionada: <strong>Empresa Sintetica {code} · Domínio {code}</strong>" in selected


def test_aggregate_pages_and_pdfs_with_all_companies(make_client):
    client = make_client(CODES)
    for path in ("/vacations", "/asos?company=6"):
        response = client.get(path)
        assert response.status_code == 200
    vacations = client.get("/vacations.pdf")
    assert vacations.status_code == 200 and vacations.content.startswith(b"%PDF")
    text = pdf_text(vacations)
    assert "Pessoa 6-1" in text and "Pessoa 100016-1" in text and "Pessoa 99999-1" in text
    asos = client.get("/asos.pdf?company=100016")
    assert asos.status_code == 200 and "Pessoa 100016-1" in pdf_text(asos) and "Pessoa 6-1" not in pdf_text(asos)


@pytest.mark.parametrize("scope", [(6,), (99999, 100016), (1, 6, 10211)])
def test_scoped_users_never_see_other_of_the_131_companies(make_client, scope):
    client = make_client(scope)
    others = [c for c in CODES if c not in scope]
    for path in ("/vacations", "/vacations.pdf", "/", *(f"/vacations?company={c}" for c in scope)):
        response = client.get(path)
        content = pdf_text(response) if path.endswith(".pdf") else response.text
        assert not re.search(r"Pessoa (?:%s)-\d" % "|".join(map(str, others)), content), path
        assert not re.search(r"Empresa Sintetica (?:%s)\b" % "|".join(map(str, others)), content), path
    for other in (others[0], others[-1], 100016 if 100016 not in scope else 6):
        content = client.get(f"/vacations?company={other}").text + pdf_text(client.get(f"/vacations.pdf?company={other}"))
        assert not re.search(r"Pessoa %d-\d|Empresa Sintetica %d\b" % (other, other), content), other


def test_panel_counts_per_company_are_reconcilable(database):
    data = load_snapshot(database)
    assert sorted(row["codi_emp"] for row in data["companies"]) == sorted(CODES)
    assert len(data["company_state"]) == 131
    assert sum(1 for row in data["employees"] if row["codi_emp"] == 6) == 4
    assert len(data["employees"]) == 130 * 2 + 4
