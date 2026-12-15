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
from integracao_bd_dominio.web import create_app, select_vacations, vacation_status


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
    monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", '{"usuario_sintetico":[1,2]}')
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
    # Sem empresa selecionada, o painel não agrega ASOs entre empresas.
    assert re.search(
        r"ASOs vencidos.*?<strong[^>]*>—</strong>.*?Selecione uma empresa",
        dashboard,
        re.DOTALL,
    )
    # UX-02: sem empresa selecionada não há indicadores de ASO, logo não há aviso de classificação.
    assert "Classificação funcional pendente" not in dashboard
    assert "Revisar registros" not in dashboard
    selected = client.get("/?company=2").text
    assert "pode estar incompleto até a classificação ser concluída" in selected
    assert (
        "Classificação funcional pendente para 1 funcionário(s) da empresa selecionada"
        in selected
    )
    assert "Ativo Sintético" not in client.get("/asos?status=vencido").text
    overdue = client.get("/asos?company=1&status=vencido").text
    overdue_pdf = pdf_text(client.get("/asos.pdf?company=1&status=vencido"))
    for name in ("Ativo Sintético", "Afastado Sintético"):
        assert name in overdue and name in overdue_pdf
    overdue = client.get("/asos?company=2&status=vencido").text
    overdue_pdf = pdf_text(client.get("/asos.pdf?company=2&status=vencido"))
    for name in ("Desligado Sintético", "Incerto Sintético"):
        assert name not in overdue and name not in overdue_pdf
    assert "Classificação funcional pendente" in overdue_pdf
    unknown_filter = urlencode({"company": 2, "status": "situação funcional desconhecida"})
    unknown = client.get("/asos?" + unknown_filter).text
    assert "Incerto Sintético" not in unknown
    assert "Ativo Sintético" not in unknown
    unknown_pdf = pdf_text(client.get("/asos.pdf?" + unknown_filter))
    assert "Incerto Sintético" not in unknown_pdf
    assert "Classificação funcional pendente" in unknown_pdf
    for company, expected in (
        (1, {"Ativo Sintético", "Afastado Sintético"}),
        (2, set()),
    ):
        html = client.get(f"/asos?company={company}").text
        text = pdf_text(client.get(f"/asos.pdf?company={company}"))
        for name in (
            "Ativo Sintético",
            "Afastado Sintético",
            "Desligado Sintético",
            "Incerto Sintético",
        ):
            assert (name in html) is (name in expected)
            assert (name in text) is (name in expected)
        assert ("Classificação funcional pendente" in text) is (company == 2)


@pytest.mark.parametrize("policy", [None, '{"usuario_sintetico":[1]}'])
def test_persistent_source_denies_missing_policy_and_unauthorized_company(
    tmp_path, monkeypatch, policy
):
    db = tmp_path / "panel.sqlite3"
    import_snapshot(db, synthetic_snapshot())
    client_for(monkeypatch, StoredSource(db))  # demais variáveis sintéticas
    if policy is None:
        monkeypatch.delenv("IBD_WEB_COMPANY_AUTHORIZATION")
    else:
        monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", policy)
    client = TestClient(
        create_app(StoredSource(db)), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)
    )
    sign_in(client)
    denied = ("Desligado Sintético", "Incerto Sintético", "Empresa Sintética B")
    pages = [
        client.get("/").text,
        client.get("/vacations").text,
        client.get("/vacations?company=2").text,
        client.get("/asos?company=2").text,
        pdf_text(client.get("/vacations.pdf?company=2")),
        pdf_text(client.get("/asos.pdf?company=2")),
    ]
    for content in pages:
        for name in denied:
            assert name not in content
    vacations = client.get("/vacations?company=1").text
    assert ("Ativo Sintético" in vacations) is (policy is not None)


def test_vacation_days_are_original_without_partial_inference(tmp_path, monkeypatch):
    db = tmp_path / "panel.sqlite3"
    import_snapshot(db, synthetic_snapshot())
    source = StoredSource(db)
    rows = select_vacations(source)
    assert [row["days_taken"] for row in rows] == [0, 5, 40]
    assert {row["group"] for row in rows} == {"Usufruto não classificado"}
    assert [row["original_status"] for row in rows] == [
        "CODIGO_ZERO",
        "CODIGO_CINCO",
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
        "CODIGO_INCONSISTENTE",
    ):
        assert code in html and code in compact_pdf
    assert "Usufruto não classificado" in html and "Usufruto não classificado" in text
    assert (
        "Parcialmente usufruídas" not in html and "Parcialmente usufruídas" not in text
    )
    assert "Dias gozados" in html
    assert "Dias restantes" in html and "Não calculado" in html
    assert "Informação ausente" in html and "Informaçãoausente" in compact_pdf
    assert "Nãocalculado" in compact_pdf


@pytest.mark.parametrize("deadline,expected", [
    (date(2025, 12, 31), "prazo vencido"),
    (date(2026, 1, 1), "próximas do prazo"),
    (date(2026, 2, 10), "próximas do prazo"),
    (date(2026, 2, 11), "no prazo"),
    (None, "informação ausente"),
    ("inválida", "informação ausente"),
    (datetime(2026, 1, 1), "informação ausente"),
])
def test_vacation_deadline_boundaries_and_unusable_values(deadline, expected):
    assert vacation_status({"deadline": deadline}, date(2026, 1, 1)) == expected


def test_vacation_unconfirmed_period_visible_in_html_and_pdf(monkeypatch):
    class Source(DemoSource):
        def vacations(self):
            row = super().vacations()[0].copy()
            return [{**row, "deadline": None, "period_start": None,
                     "days_entitled": None, "days_taken": None,
                     "days_bonus": None, "original_status": "CODIGO_NAO_CONFIRMADO",
                     "functional_status": "desconhecida", "programming": None}]

    client = client_for(monkeypatch, Source())
    sign_in(client)
    html = client.get("/vacations").text
    pdf = pdf_text(client.get("/vacations.pdf"))
    compact_pdf = re.sub(r"\s+", "", pdf)
    assert "Usufruto não classificado" in html and "Usufruto não classificado" in pdf
    assert "informação ausente" in html and "informaçãoausente" in compact_pdf
    assert "Não calculado" in html and "Nãocalculado" in compact_pdf
    assert "CODIGO_NAO_CONFIRMADO" in html and "CODIGO_NAO_CONFIRMADO" in compact_pdf
    assert "Parcialmente usufruídas" not in html and "Parcialmente usufruídas" not in pdf


def test_vacations_excludes_only_departed_and_preserves_scope(tmp_path, monkeypatch):
    data = synthetic_snapshot()
    data["version"] = 2
    vacation_employee = {**data["employees"][0], "i_empregados": 12,
                         "nome": "Ferias Sintetico", "situacao_funcional": "ferias"}
    data["employees"].append(vacation_employee)
    data["vacations"].append({**data["vacations"][0], "i_empregados": 12})
    data["employees"][1]["i_filiais"] = 2
    db = tmp_path / "panel.sqlite3"
    import_snapshot(db, data)
    source = StoredSource(db)
    rows = select_vacations(source)
    assert {row["functional_status"] for row in rows} == {
        "ativo", "afastado", "ferias", "desconhecida"
    }
    assert all(row["employee"] != "Desligado Sintético" for row in rows)

    client = client_for(monkeypatch, source)
    sign_in(client)
    for query, present, absent in [
        ("", ("Ativo Sintético", "Afastado Sintético", "Ferias Sintetico", "Incerto Sintético"), ("Desligado Sintético",)),
        ("?company=1&branch=1", ("Ativo Sintético", "Ferias Sintetico"), ("Afastado Sintético", "Incerto Sintético", "Desligado Sintético")),
        ("?company=1&branch=2", ("Afastado Sintético",), ("Ativo Sintético", "Ferias Sintetico", "Incerto Sintético", "Desligado Sintético")),
    ]:
        html = client.get("/vacations" + query).text
        pdf = pdf_text(client.get("/vacations.pdf" + query))
        for name in present:
            assert name in html and name in pdf
        for name in absent:
            assert name not in html and name not in pdf
    html = client.get("/vacations?company=2").text
    pdf = pdf_text(client.get("/vacations.pdf?company=2"))
    assert "Situação funcional não confirmada" in html
    assert "Situaçãofuncionalnãoconfirmada" in re.sub(r"\s+", "", pdf)

    monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", '{"usuario_sintetico":[1]}')
    restricted = TestClient(create_app(source), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    sign_in(restricted)
    assert "Incerto Sintético" not in restricted.get("/vacations?company=2").text
    assert "Incerto Sintético" not in pdf_text(restricted.get("/vacations.pdf?company=2"))


@pytest.mark.parametrize("include_departed", [False, True])
@pytest.mark.parametrize("allowed,expected", [([1, 2], 4), ([1], 3), ([], 0)])
def test_dashboard_vacations_matches_authorized_upcoming_report(
    monkeypatch, include_departed, allowed, expected
):
    import json
    import integracao_bd_dominio.web as web

    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 1, 1)

    monkeypatch.setattr(web, "date", FixedDate)

    class Source(DemoSource):
        def companies(self):
            return [{"id": i, "name": f"Empresa {i}"} for i in (1, 2, 3)]

        def vacations(self):
            specs = [
                (1, 1, "Ativo", "ativo", 0),
                (1, 2, "Afastado", "afastado", 40),
                (1, 1, "Ferias", "ferias", 1),
                (2, 1, "Incerto", "desconhecida", 1),
                (3, 1, "Restrito", "ativo", 1),
                (1, 1, "Vencido", "ativo", -1),
                (1, 1, "Futuro", "ativo", 41),
            ]
            if include_departed:
                specs.append((1, 1, "Desligado", "desligado", 1))
            return [
                {"id": (company, index, 1), "company_id": company,
                 "branch_id": branch, "company": f"Empresa {company}",
                 "employee": name, "functional_status": state,
                 "period_start": None, "period_end": None,
                 "deadline": date(2026, 1, 1) + timedelta(days=days),
                 "programming": None}
                for index, (company, branch, name, state, days) in enumerate(specs)
            ]

        def certificates(self):
            return []

    source = Source()
    client_for(monkeypatch, source)  # Configure the synthetic login environment.
    monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", json.dumps({"usuario_sintetico": allowed}))
    client = TestClient(create_app(source), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    sign_in(client)
    dashboard = client.get("/").text
    assert re.search(rf"Férias próximas do prazo.*?<strong[^>]*>{expected}</strong>", dashboard, re.DOTALL)
    report = client.get("/vacations", params={"status": "próximas do prazo"}).text
    for company, name in [(1, "Ativo"), (1, "Afastado"), (1, "Ferias"), (2, "Incerto"), (3, "Restrito")]:
        assert (f">{name}" in report) == (company in allowed)
    assert ">Desligado" not in report
    assert ">Vencido" not in report and ">Futuro" not in report
    if allowed == [1, 2]:
        branch = client.get("/vacations", params={"company": 1, "branch": 1, "status": "próximas do prazo"}).text
        assert ">Ativo" in branch and ">Ferias" in branch
        assert ">Afastado" not in branch and ">Incerto" not in branch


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
    assert "Programação" in text.replace("\n", "") and "confirmada" in text
    assert "Parcialmente usufruídas" not in text
