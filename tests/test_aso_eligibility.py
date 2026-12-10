"""Elegibilidade operacional A1 com fontes e sessões ASGI sintéticas."""

import re
from copy import deepcopy
from datetime import date, timedelta
from html import unescape
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from integracao_bd_dominio import web
from integracao_bd_dominio.aso_types import type_key
from integracao_bd_dominio.demo_data import DemoSource
from integracao_bd_dominio.report_rules import eligible_for_operational_aso

TODAY = date(2026, 1, 15)
STATES = ("ativo", "afastado", "desligado", "desconhecida", None)
BOUNDARIES = (
    (-1, "vencido"),
    (0, "vence hoje"),
    (30, "próximo do vencimento"),
    (31, "fora da janela"),
    (None, "Sem data — revisar"),
)


def certificate(state, offset, *, employee=1, entry=1):
    return {
        "id": (1, employee, entry),
        "company_id": 1,
        "company": "Empresa A1 sintética",
        "employee": f"Pessoa A1 {employee:02d}-{entry:02d}",
        "functional_status": state,
        "type": f"TIPO_A1_{employee}",
        "expiration": None if offset is None else TODAY + timedelta(days=offset),
    }


class Source(DemoSource):
    def __init__(self, rows):
        self.rows = rows

    def certificates(self):
        return self.rows


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("offset,expected_status", BOUNDARIES)
def test_all_functional_states_and_expiration_boundaries(
    state, offset, expected_status
):
    source = Source([certificate(state, offset)])
    original = deepcopy(source.rows)
    selected = web.select_asos(source, company=1, today=TODAY)
    eligible = state in {"ativo", "afastado"}
    assert eligible_for_operational_aso(state) is eligible
    assert len(selected) == (1 if eligible else 0)
    if eligible:
        assert selected[0]["status"] == expected_status
        assert selected[0]["expiration"] == original[0]["expiration"]
    assert source.rows == original


@pytest.mark.parametrize("state", ["desligado", "desconhecida", None])
def test_eligibility_precedes_alert_classification(monkeypatch, state):
    def forbidden(*args):
        pytest.fail("Vínculo inelegível alcançou a classificação operacional")

    monkeypatch.setattr(web, "aso_status", forbidden)
    assert web.select_asos(Source([certificate(state, -1)]), company=1, today=TODAY) == []


@pytest.mark.parametrize("state", ["INATIVO_NAO_MAPEADO", "ativo ", 1, ""])
def test_unrecognized_state_keeps_existing_rejection(state):
    with pytest.raises(ValueError, match="Situação funcional não validada"):
        web.select_asos(Source([certificate(state, 0)]), company=1, today=TODAY)


@pytest.fixture
def operational_client(monkeypatch):
    class LocalDate(date):
        @classmethod
        def today(cls):
            return TODAY

    monkeypatch.setattr(web, "date", LocalDate)
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.setenv("IBD_WEB_USER", "a1-synthetic")
    monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", '{"a1-synthetic":[1,2]}')
    monkeypatch.setenv("IBD_WEB_PASSWORD", "a1-synthetic-password")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", "a1-synthetic-session-secret-over-32")
    rows = [
        certificate(state, offset, employee=person, entry=entry)
        for person, state in enumerate(STATES, 1)
        for entry, (offset, _) in enumerate(BOUNDARIES, 1)
    ]
    source = Source(rows)
    with TestClient(
        web.create_app(source),
        base_url="http://127.0.0.1",
        client=("127.0.0.1", 50000),
    ) as client:
        page = client.get("/login")
        token = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
        response = client.post(
            "/login",
            data={
                "user": "a1-synthetic",
                "password": "a1-synthetic-password",
                "csrf": token,
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        yield client, source


def names(text):
    return set(re.findall(r"Pessoa A1 \d{2}-\d{2}", text))


@pytest.mark.parametrize(
    "filters,entries",
    [
        ({}, set()),
        ({"company": "1"}, {1, 2, 3, 4, 5}),
        ({"company": "1", "type": "TIPO_A1_1"}, {1, 2, 3, 4, 5}),
        ({"company": "1", "status": "vencido"}, {1}),
        ({"company": "1", "status": "vence hoje"}, {2}),
        ({"company": "1", "status": "próximo do vencimento"}, {3}),
        ({"company": "1", "status": "fora da janela"}, {4}),
        ({"company": "1", "status": "Sem data — revisar"}, {5}),
        ({"status": "situação funcional desconhecida"}, set()),
        ({"status": "fora do relatório de vencidos"}, set()),
        ({"company": "1", "type": "TIPO_A1_3"}, set()),
        ({"company": "1", "type": "TIPO_A1_4", "status": "no prazo"}, set()),
        ({"company": "1", "type": "TIPO_A1_5", "status": "informação ausente"}, set()),
        (
            {
                "company": "1",
                "status": "próximo do vencimento",
                "expiration_from": TODAY.isoformat(),
                "expiration_to": (TODAY + timedelta(days=30)).isoformat(),
            },
            {3},
        ),
    ],
)
def test_operational_html_and_pdf_match_without_filter_bypass(
    operational_client, filters, entries
):
    client, source = operational_client
    original = deepcopy(source.rows)
    html = client.get("/asos", params=filters)
    pdf = client.get("/asos.pdf", params=filters)
    assert html.status_code == pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.headers["cache-control"] == "no-store"
    text = "\n".join(
        page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages
    )
    people = {1} if filters.get("type") == "TIPO_A1_1" else {1, 2}
    expected = {
        f"Pessoa A1 {person:02d}-{entry:02d}" for person in people for entry in entries
    }
    assert names(html.text) == names(text) == expected
    assert "pode estar incompleto até a classificação ser concluída" in html.text
    assert "pode estar incompleto até a classificação ser concluída" in " ".join(text.split())
    assert source.rows == original


def test_dashboard_options_and_unique_pending_employee_count(operational_client):
    client, _ = operational_client
    dashboard = client.get("/").text
    assert re.search(r"ASOs vencidos.*?<strong[^>]*>—</strong>", dashboard, re.DOTALL)
    assert re.search(r"ASOs próximos do vencimento.*?<strong[^>]*>—</strong>", dashboard, re.DOTALL)
    # UX-02: o aviso só aparece quando os indicadores de ASO de uma empresa são exibidos.
    assert "Classificação funcional pendente" not in dashboard
    counts = [
        int(m.group(1)) if (m := re.search(
            r"Classificação funcional pendente para (\d+) funcionário\(s\) da empresa selecionada",
            client.get("/", params={"company": c}).text)) else 0
        for c in ("1", "2")
    ]
    assert sum(counts) == 2  # vínculos únicos, contados por empresa
    html = client.get("/asos", params={"company": "1"}).text
    for value in ("TIPO_A1_1", "TIPO_A1_2"):
        assert f'value="{type_key(value)}"' in unescape(html)
    for value in (
        "TIPO_A1_3",
        "TIPO_A1_4",
        "TIPO_A1_5",
        "situação funcional desconhecida",
        "fora do relatório de vencidos",
    ):
        assert value not in html
