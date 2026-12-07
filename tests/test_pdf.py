import re
from datetime import UTC, datetime, timedelta
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from integracao_bd_dominio.demo_data import DemoSource
from integracao_bd_dominio.snapshots import import_snapshot
from integracao_bd_dominio.web import create_app


def pdf_text(response):
    assert response.status_code == 200
    assert response.content.startswith(b"%PDF-")
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["cache-control"] == "no-store"
    return "\n".join(
        page.extract_text() for page in PdfReader(BytesIO(response.content)).pages
    )


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("IBD_WEB_USER", "test")
    monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", '{"test":[1,2]}')
    monkeypatch.setenv("IBD_WEB_PASSWORD", "synthetic_secret")
    monkeypatch.setenv(
        "IBD_WEB_SESSION_SECRET", "synthetic_session_secret_longer_than_32"
    )
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "demo")
    app = create_app()
    return TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))


def login(client):
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(
        1
    )
    client.post(
        "/login", data={"user": "test", "password": "synthetic_secret", "csrf": token}
    )


@pytest.mark.parametrize("path", ["/vacations.pdf", "/asos.pdf"])
def test_pdf_routes_require_authentication(client, path):
    response = client.get(path, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_demo_vacations_pdf_matches_html_filter(client):
    login(client)
    query = "?company=1&status=pr%C3%B3ximas%20do%20prazo"
    html = client.get("/vacations" + query).text
    text = pdf_text(client.get("/vacations.pdf" + query))
    assert "Pessoa Fictícia A" in html and "Pessoa Fictícia A" in text
    assert "Pessoa Fictícia B" not in html and "Pessoa Fictícia B" not in text
    assert "DEMONSTRAÇÃO - DADOS FICTÍCIOS" in text
    assert re.search(r"Dias\s+disponíveis", text)
    assert "Nãocalculado" in re.sub(r"\s+", "", text)
    assert "Código não" in text and "informado" in text


def test_demo_aso_pdf_filters_and_excludes_departed_from_overdue(client):
    login(client)
    text = pdf_text(client.get("/asos.pdf?company=1&status=vencido"))
    assert "Pessoa Fictícia A" in text
    assert "Pessoa Fictícia D" not in text
    assert "Pessoa Fictícia D" not in client.get("/asos?company=1&status=vencido").text
    missing = pdf_text(client.get("/asos.pdf?status=informa%C3%A7%C3%A3o%20ausente"))
    assert "Pessoa Fictícia B" not in missing
    assert "Nenhum registro" in missing
    assert "Classificação funcional pendente" in missing
    assert "Nenhum registro" in pdf_text(client.get("/asos.pdf?company=99"))
    assert "Pessoa Fictícia C" in pdf_text(
        client.get("/asos.pdf?company=1&type=Tipo%20fict%C3%ADcio%20Y")
    )
    assert "Pessoa Fictícia A" not in pdf_text(
        client.get("/asos.pdf?expiration_from=2099-01-01")
    )


def test_pdf_escapes_html_and_preserves_special_characters(client):
    class Source(DemoSource):
        def vacations(self):
            rows = super().vacations()
            rows[0]["employee"] = "José & <script>alert(1)</script>"
            rows[0]["programming"] = "Programado"
            rows[0]["days_taken"] = 5
            return rows

    app = create_app(Source())
    custom = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    login(custom)
    text = pdf_text(custom.get("/vacations.pdf"))
    compact_text = re.sub(r"\s+", "", text)
    assert "José&" in compact_text
    assert "<script>alert(1)</script>" in compact_text
    assert "Programadas" in text
    html = custom.get("/vacations").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_persistent_stale_pdf_and_original_status(tmp_path, monkeypatch, client):
    db = tmp_path / "panel.sqlite3"
    snapshot = {
        "snapshot_id": str(uuid4()),
        "version": 1,
        "generated_at": (datetime.now(UTC) - timedelta(days=3)).isoformat(),
        "companies": [{"codi_emp": 1, "nome_emp": "Empresa Sintética"}],
        "employees": [
            {
                "codi_emp": 1,
                "i_empregados": 2,
                "i_filiais": 3,
                "nome": "Pessoa Sintética",
                "situacao_funcional": "desconhecida",
            }
        ],
        "vacations": [
            {
                "codi_emp": 1,
                "i_empregados": 2,
                "i_ferias_aquisitivos": 4,
                "data_inicio": "2025-01-01",
                "data_fim": "2025-12-31",
                "limite_para_gozo": None,
                "situacao": "CODIGO_X",
                "dias_gozados": 5,
            }
        ],
        "certificates": [
            {
                "codi_emp": 1,
                "i_empregados": 2,
                "i_atestado_ocupacional": 5,
                "data": "2026-01-01",
                "tipo": "X",
                "data_vencimento": "2026-01-02",
            }
        ],
    }
    import_snapshot(db, snapshot)
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "persistent")
    monkeypatch.setenv("IBD_SQLITE_PATH", str(db))
    persistent = TestClient(
        create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)
    )
    login(persistent)
    vacations = pdf_text(persistent.get("/vacations.pdf"))
    assert "geração informada do snapshot está fora da janela" in vacations
    assert "Importação local dentro da janela" in vacations
    assert "CODIGO_X" in vacations
    assert "Usufruto não classificado" in vacations
    assert "Parcialmente usufruídas" not in vacations
    assert re.search(r"/\s*5\s*/", vacations)
    assert "DEMONSTRAÇÃO" not in vacations
    asos = pdf_text(persistent.get("/asos.pdf"))
    assert "Classificação funcional pendente" in asos
    assert "Pessoa Sintética" not in asos
    assert "Nenhum registro" in asos
    filtered = pdf_text(persistent.get("/asos.pdf?status=vencido"))
    assert "Nenhum registro" in filtered
    assert "Pessoa Sintética" not in filtered
