"""Regras funcionais com snapshots e pessoas inteiramente sintéticos."""

import re
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from integracao_bd_dominio.demo_data import DemoSource
from integracao_bd_dominio.snapshots import import_snapshot, validate_snapshot
from integracao_bd_dominio.stored_data import StoredSource
from integracao_bd_dominio.web import create_app, select_vacations


def synthetic_snapshot():
    people = (
        (1, 10, "Ativo Sintético", "ativo", 0, "CODIGO_ZERO"),
        (1, 11, "Afastado Sintético", "afastado", 5, "CODIGO_CINCO"),
        (2, 20, "Desligado Sintético", "desligado", 30, "CODIGO_TRINTA"),
        (2, 21, "Incerto Sintético", "desconhecida", 40, "CODIGO_INCONSISTENTE"),
    )
    return {
        "snapshot_id": str(uuid4()),
        "version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "companies": [
            {"codi_emp": 1, "nome_emp": "Empresa Sintética A"},
            {"codi_emp": 2, "nome_emp": "Empresa Sintética B"},
        ],
        "employees": [
            {
                "codi_emp": company,
                "i_empregados": employee,
                "i_filiais": 1,
                "nome": name,
                "situacao_funcional": state,
            }
            for company, employee, name, state, _, _ in people
        ],
        "vacations": [
            {
                "codi_emp": company,
                "i_empregados": employee,
                "i_ferias_aquisitivos": 1,
                "data_inicio": "2025-01-01",
                "data_fim": "2025-12-31",
                "limite_para_gozo": None,
                "situacao": code,
                "dias_direito": 30,
                "dias_gozados": taken,
                "dias_abono": None if taken == 40 else 0,
            }
            for company, employee, _, _, taken, code in people
        ],
        "certificates": [
            {
                "codi_emp": company,
                "i_empregados": employee,
                "i_atestado_ocupacional": 1,
                "data": None,
                "tipo": "TIPO_SINTETICO",
                "data_vencimento": (date.today() - timedelta(days=1)).isoformat(),
            }
            for company, employee, _, _, _, _ in people
        ],
    }


def client_for(monkeypatch, source):
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.setenv("IBD_WEB_USER", "usuario_sintetico")
    monkeypatch.setenv("IBD_WEB_PASSWORD", "senha_sintetica")
    monkeypatch.setenv(
        "IBD_WEB_SESSION_SECRET", "segredo_sintetico_longo_para_testes_123456789"
    )
    return TestClient(
        create_app(source), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)
    )


def sign_in(client):
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(
        1
    )
    assert (
        client.post(
            "/login",
            data={
                "user": "usuario_sintetico",
                "password": "senha_sintetica",
                "csrf": token,
            },
        ).status_code
        == 200
    )


def pdf_text(response):
    assert response.status_code == 200
    return "\n".join(
        page.extract_text() for page in PdfReader(BytesIO(response.content)).pages
    )


def test_contract_accepts_four_states_and_legacy_null(tmp_path):
    data = synthetic_snapshot()
    assert validate_snapshot(data) is data
    data["employees"][3]["situacao_funcional"] = None
    assert validate_snapshot(data) is data
    db = tmp_path / "panel.sqlite3"
    import_snapshot(db, data)
    states = [row["functional_status"] for row in StoredSource(db).certificates()]
    assert states == ["ativo", "afastado", "desligado", "desconhecida"]
    assert StoredSource(db).unknown_employee_count() == 1
    data["employees"][3]["situacao_funcional"] = "CODIGO_NAO_VALIDADO"
    with pytest.raises(ValueError, match="Situação funcional"):
        validate_snapshot(data)


def test_aso_dashboard_list_pdf_and_company_scope(tmp_path, monkeypatch):
    db = tmp_path / "panel.sqlite3"
    import_snapshot(db, synthetic_snapshot())
    client = client_for(monkeypatch, StoredSource(db))
    assert client.get("/asos.pdf", follow_redirects=False).status_code == 303
    sign_in(client)
    dashboard = client.get("/").text
    assert re.search(r"ASOs vencidos</span><strong>2</strong>", dashboard)
    assert (
        "1 ASO(s) com vencimento passado e situação funcional desconhecida" in dashboard
    )
    assert (
        "Classificação funcional pendente para 1 funcionário(s) no conjunto atual"
        in dashboard
    )
    overdue = client.get("/asos?status=vencido").text
    overdue_pdf = pdf_text(client.get("/asos.pdf?status=vencido"))
    for name in ("Ativo Sintético", "Afastado Sintético"):
        assert name in overdue and name in overdue_pdf
    for name in ("Desligado Sintético", "Incerto Sintético"):
        assert name not in overdue and name not in overdue_pdf
    assert "Classificação funcional pendente" in overdue_pdf
    unknown_filter = urlencode({"status": "situação funcional desconhecida"})
    unknown = client.get("/asos?" + unknown_filter).text
    assert "Incerto Sintético" in unknown
    assert "Ativo Sintético" not in unknown
    assert "Incerto Sintético" in pdf_text(client.get("/asos.pdf?" + unknown_filter))
    for company, expected, excluded in (
        (1, "Ativo Sintético", "Desligado Sintético"),
        (2, "Desligado Sintético", "Ativo Sintético"),
    ):
        html = client.get(f"/asos?company={company}").text
        text = pdf_text(client.get(f"/asos.pdf?company={company}"))
        assert expected in html and expected in text
        assert excluded not in html and excluded not in text
        assert ("Classificação funcional pendente" in text) is (company == 2)


def test_vacation_days_are_original_without_partial_inference(tmp_path, monkeypatch):
    db = tmp_path / "panel.sqlite3"
    import_snapshot(db, synthetic_snapshot())
    source = StoredSource(db)
    rows = select_vacations(source)
    assert [row["days_taken"] for row in rows] == [0, 5, 30, 40]
    assert {row["group"] for row in rows} == {"Usufruto não classificado"}
    assert [row["original_status"] for row in rows] == [
        "CODIGO_ZERO",
        "CODIGO_CINCO",
        "CODIGO_TRINTA",
        "CODIGO_INCONSISTENTE",
    ]
    client = client_for(monkeypatch, source)
    sign_in(client)
    html = client.get("/vacations").text
    text = pdf_text(client.get("/vacations.pdf"))
    compact_pdf = re.sub(r"\s+", "", text)
    for code in (
        "CODIGO_ZERO",
        "CODIGO_CINCO",
        "CODIGO_TRINTA",
        "CODIGO_INCONSISTENTE",
    ):
        assert code in html and code in compact_pdf
    assert "Usufruto não classificado" in html and "Usufruto não classificado" in text
    assert (
        "Parcialmente usufruídas" not in html and "Parcialmente usufruídas" not in text
    )
    assert "Dias gozados" in html
    assert "Informação ausente" in html and "Informaçãoausente" in compact_pdf
    assert "Nãocalculado" in compact_pdf


def test_explicit_programming_still_has_its_own_group(monkeypatch):
    class Programmed(DemoSource):
        def vacations(self):
            rows = super().vacations()
            rows[0]["programming"] = "Programação sintética confirmada"
            rows[0]["days_taken"] = 30
            return rows

    client = client_for(monkeypatch, Programmed())
    sign_in(client)
    html = client.get("/vacations").text
    text = pdf_text(client.get("/vacations.pdf"))
    assert "Programadas" in html and "Programadas" in text
    assert "Programação sintética confirmada" in html
    assert "Programação" in text and "confirmada" in text
    assert "Parcialmente usufruídas" not in text
