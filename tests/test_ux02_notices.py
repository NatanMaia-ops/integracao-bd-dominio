"""UX-02: avisos operacionais, horário de Brasília e ressalvas por módulo (dados sintéticos)."""

import re
import sqlite3
import zoneinfo
from datetime import UTC, datetime, timedelta
from io import BytesIO

from fastapi.testclient import TestClient
from pypdf import PdfReader
from test_f2_branch_projection import snapshot

from integracao_bd_dominio import provenance
from integracao_bd_dominio.provenance import format_brasilia
from integracao_bd_dominio.snapshots import import_snapshot


def test_brasilia_format_from_utc_and_fallback_without_tz_database(monkeypatch):
    moment = datetime(2026, 12, 10, 17, 5, 9, tzinfo=UTC)
    assert format_brasilia(moment) == "10/12/2026 14:05:09 (horário de Brasília)"
    assert format_brasilia(moment, label=False) == "10/12/2026 14:05:09"
    assert format_brasilia(None) == "Não disponível no conjunto atual"

    def missing(key):
        raise zoneinfo.ZoneInfoNotFoundError(key)

    monkeypatch.setattr(provenance, "ZoneInfo", missing)
    assert format_brasilia(moment, label=False) == "10/12/2026 14:05:09"


def _client(tmp_path, monkeypatch, *, imported_hours_ago=1, failed=False, unknown_employee=False):
    from integracao_bd_dominio.stored_data import StoredSource
    from integracao_bd_dominio.web import create_app

    db = tmp_path / "panel.sqlite3"
    data = snapshot()
    data["generated_at"] = (datetime.now(UTC) - timedelta(hours=imported_hours_ago + 1)).isoformat()
    if unknown_employee:
        data["employees"][0]["situacao_funcional"] = "desconhecida"
    assert import_snapshot(db, data)
    with sqlite3.connect(db) as connection:
        connection.execute("UPDATE snapshot_meta SET imported_at=?",
                           ((datetime.now(UTC) - timedelta(hours=imported_hours_ago)).isoformat(),))
    if failed:
        from integracao_bd_dominio.snapshots import record_import_failure
        assert record_import_failure(db)
    for key, value in {"IBD_WEB_ENV": "development", "IBD_WEB_USER": "synthetic",
                       "IBD_WEB_PASSWORD": "synthetic-password",
                       "IBD_WEB_SESSION_SECRET": "synthetic-secret-at-least-32-bytes",
                       "IBD_WEB_COMPANY_AUTHORIZATION": '{"synthetic":[1,2]}'}.items():
        monkeypatch.setenv(key, value)
    client = TestClient(create_app(StoredSource(db)), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(1)
    assert client.post("/login", data={"user": "synthetic", "password": "synthetic-password", "csrf": token},
                       follow_redirects=False).status_code == 303
    return client


def _banner(html):
    """Região de avisos operacionais (acima do conteúdo), vazia no estado normal."""
    match = re.search(r'<div class="notices-stack.*?</div>\s*(?:</div>|<)', html, re.DOTALL)
    return match.group(0) if match else ""


def test_normal_state_has_no_permanent_banners_and_keeps_caveats_in_about(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    for path in ("/", "/vacations", "/asos"):
        page = client.get(path).text
        assert 'role="alert"' not in page
        if path != "/asos":  # /asos pode exibir a classificação pendente (aviso do módulo afetado)
            assert "notices-stack" not in page
        assert "Dados atualizados" in page and "horário de Brasília" in page
        assert "UTC+0000" not in page
        head, _, about = page.partition('<details class="about-data">')
        assert "Procedência não confirmada" not in head and "não homologada" not in head
        assert "ainda não passou por homologação formal" in about
        assert "procedência individual" in about
        assert "homologado" not in about.replace("homologação", "")  # nunca afirma homologação


def test_stale_import_failure_and_no_data_are_highlighted(tmp_path, monkeypatch):
    stale = _client(tmp_path, monkeypatch, imported_hours_ago=60).get("/").text
    assert 'role="alert"' in stale and "Os dados não são atualizados desde" in stale
    assert "Dados desatualizados" in stale

    other = tmp_path / "failed"
    other.mkdir()
    failed = _client(other, monkeypatch, failed=True).get("/").text
    assert 'role="alert"' in failed and "última tentativa de atualização falhou" in failed


def test_pending_classification_only_on_affected_pages(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch, unknown_employee=True)
    pages = {p: client.get(p).text for p in ("/", "/vacations", "/?company=1", "/asos?company=1")}
    for path in ("/", "/vacations"):
        assert "Classificação funcional pendente" not in pages[path]
    pending = [p for p, html in pages.items() if "Classificação funcional pendente" in html]
    assert pending and set(pending) <= {"/?company=1", "/asos?company=1"}
    assert "Classificação funcional pendente para 1 funcionário(s) da empresa selecionada" in pages["/asos?company=1"]
    assert "ASOs:" in pages["/asos?company=1"]  # ressalva do módulo em "Sobre os dados"


def test_pdf_keeps_caveats_and_uses_brasilia_time(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    response = client.get("/asos.pdf", params={"company": 1})
    text = " ".join("\n".join(p.extract_text() for p in PdfReader(BytesIO(response.content)).pages).split())
    assert "horário de Brasília" in text and "UTC+0000" not in text and "+0000" not in text
    assert "ainda não passou por homologação formal" in text
    assert "não distingue férias de situação desconhecida" in text  # snapshot sintético v1
