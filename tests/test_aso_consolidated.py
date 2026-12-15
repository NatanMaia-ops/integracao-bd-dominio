"""Testes sintéticos do incremento ASO-01 — relatório consolidado por empresa."""

from dataclasses import replace
from datetime import date, timedelta
from io import BytesIO
import re

from fastapi.testclient import TestClient
from pypdf import PdfReader
import pytest

from integracao_bd_dominio.aso_types import type_key as encode_type_key
from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio import web

TODAY = date(2026, 12, 15)


class ConsolidatedSyntheticSource:
    """Fonte sintética multiempresa com 3 empresas (2 autorizadas, 1 não autorizada)."""

    def __init__(self):
        self._companies = [
            {"id": 20, "name": "Beta Serviços", "cnpj": "22222222000191"},
            {"id": 10, "name": "Alfa Comércio", "cnpj": "11111111000180"},
            {"id": 99, "name": "Secreta Ltda", "cnpj": "99999999000199"},
        ]
        self._certificates = [
            # Empresa 20 (Beta): dois vencimentos fora de ordem + um sem data
            {
                "id": (20, 1, 1),
                "company_id": 20,
                "company": "Beta Serviços",
                "company_cnpj": "22222222000191",
                "branch_id": 1,
                "employee": "Carlos Beta",
                "type": "Periódico",
                "exam_date": date(2025, 12, 1),
                "expiration": TODAY + timedelta(days=40),
                "functional_status": "ativo",
            },
            {
                "id": (20, 2, 1),
                "company_id": 20,
                "company": "Beta Serviços",
                "company_cnpj": "22222222000191",
                "branch_id": 2,
                "employee": "Daniela Beta",
                "type": "Admissional",
                "exam_date": date(2025, 11, 1),
                "expiration": None,
                "functional_status": "ativo",
            },
            {
                "id": (20, 3, 1),
                "company_id": 20,
                "company": "Beta Serviços",
                "company_cnpj": "22222222000191",
                "branch_id": 1,
                "employee": "Ana Beta",
                "type": "Periódico",
                "exam_date": date(2025, 12, 5),
                "expiration": TODAY + timedelta(days=5),
                "functional_status": "ferias",
            },
            # Empresa 10 (Alfa): inclui histórico do mesmo vínculo + sem data + filial 1
            {
                "id": (10, 1, 1),
                "company_id": 10,
                "company": "Alfa Comércio",
                "company_cnpj": "11111111000180",
                "branch_id": 1,
                "employee": "Bruno Alfa",
                "type": "Periódico",
                "exam_date": date(2024, 1, 10),
                "expiration": TODAY - timedelta(days=10),
                "functional_status": "ativo",
            },
            {
                "id": (10, 1, 2),
                "company_id": 10,
                "company": "Alfa Comércio",
                "company_cnpj": "11111111000180",
                "branch_id": 1,
                "employee": "Bruno Alfa",
                "type": "Periódico",
                "exam_date": date(2025, 12, 10),
                "expiration": TODAY + timedelta(days=10),
                "functional_status": "ativo",
            },
            {
                "id": (10, 2, 1),
                "company_id": 10,
                "company": "Alfa Comércio",
                "company_cnpj": "11111111000180",
                "branch_id": 1,
                "employee": "Alice Alfa",
                "type": "Mudança de Função",
                "exam_date": date(2025, 10, 1),
                "expiration": None,
                "functional_status": "afastado",
            },
            # Empresa 99 (Secreta - não autorizada): nunca deve aparecer
            {
                "id": (99, 1, 1),
                "company_id": 99,
                "company": "Secreta Ltda",
                "company_cnpj": "99999999000199",
                "branch_id": 1,
                "employee": "Funcionario Secreto",
                "type": "Periódico",
                "exam_date": date(2025, 12, 1),
                "expiration": TODAY,
                "functional_status": "ativo",
            },
        ]

    def companies(self):
        return list(self._companies)

    def vacations(self):
        return []

    def certificates(self):
        return list(self._certificates)


@pytest.fixture
def consolidated_client(monkeypatch):
    class FixedDate(date):
        @classmethod
        def today(cls):
            return TODAY

    monkeypatch.setattr(web, "date", FixedDate)
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.setenv("IBD_WEB_USER", "aso-consolidated")
    monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", '{"aso-consolidated":[10,20]}')
    monkeypatch.setenv("IBD_WEB_PASSWORD", "aso-consolidated-password")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", "aso-consolidated-session-secret-32chars")
    source = ConsolidatedSyntheticSource()
    with TestClient(
        web.create_app(source),
        base_url="http://127.0.0.1",
        client=("127.0.0.1", 50000),
    ) as client:
        login_page = client.get("/login")
        token = re.search(r'name="csrf" value="([^"]+)"', login_page.text).group(1)
        resp = client.post(
            "/login",
            data={
                "user": "aso-consolidated",
                "password": "aso-consolidated-password",
                "csrf": token,
            },
            follow_redirects=False,
        )
        assert resp.status_code == 303
        yield client


def _pdf_text(content: bytes) -> str:
    reader = PdfReader(BytesIO(content))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def _table_rows_text(html: str) -> list[str]:
    tbody = html.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    return re.findall(r"<tr>(.*?)</tr>", tbody, flags=re.DOTALL)


def test_consolidated_orders_companies_and_expirations_with_nulls_last_and_excludes_unauthorized(
    consolidated_client,
):
    html_resp = consolidated_client.get("/asos", params={"scope": "all"})
    pdf_resp = consolidated_client.get("/asos.pdf", params={"scope": "all", "company": "99"})
    assert html_resp.status_code == 200
    assert pdf_resp.status_code == 200
    assert "Todas as empresas autorizadas" in html_resp.text

    # CSP sem JavaScript e sem <script>
    assert "script-src 'none'" in html_resp.headers["content-security-policy"]
    assert "<script" not in html_resp.text.lower()

    # Empresa não autorizada nunca aparece no HTML nem no PDF
    assert "Secreta Ltda" not in html_resp.text
    assert "Funcionario Secreto" not in html_resp.text
    pdf_text = _pdf_text(pdf_resp.content)
    assert "Secreta Ltda" not in pdf_text
    assert "Funcionario Secreto" not in pdf_text

    # Ordem no HTML: Alfa Comércio (10) antes de Beta Serviços (20)
    # Dentro de Alfa: Bruno Alfa (TODAY-10d), Bruno Alfa (TODAY+10d), Alice Alfa (sem data)
    # Dentro de Beta: Ana Beta (TODAY+5d), Carlos Beta (TODAY+40d), Daniela Beta (sem data)
    rows = _table_rows_text(html_resp.text)
    assert len(rows) == 6
    observed_order = [
        ("Alfa Comércio", "05/12/2026"),
        ("Alfa Comércio", "25/12/2026"),
        ("Alfa Comércio", "Informação ausente"),
        ("Beta Serviços", "20/12/2026"),
        ("Beta Serviços", "24/01/2027"),
        ("Beta Serviços", "Informação ausente"),
    ]
    for tr_html, (comp, exp_str) in zip(rows, observed_order, strict=True):
        assert comp in tr_html
        assert exp_str in tr_html

    # PDF agrupado por empresa na mesma ordem
    alfa_pos = pdf_text.find("Alfa Comércio")
    beta_pos = pdf_text.find("Beta Serviços")
    assert 0 <= alfa_pos < beta_pos
    assert "Escopo: Todas as empresas autorizadas" in pdf_text
    for name in ("Bruno Alfa", "Alice Alfa", "Ana Beta", "Carlos Beta", "Daniela Beta"):
        assert name in pdf_text


def test_consolidated_branch_filter_does_not_mix_companies(consolidated_client):
    # Filial 1 existe tanto na Alfa (10) quanto na Beta (20); Daniela Beta está na filial 2
    html_b1 = consolidated_client.get("/asos", params={"scope": "all", "branch": "1"})
    pdf_b1 = consolidated_client.get("/asos.pdf", params={"scope": "all", "branch": "1"})
    assert html_b1.status_code == pdf_b1.status_code == 200
    for text in (html_b1.text, _pdf_text(pdf_b1.content)):
        assert "Bruno Alfa" in text
        assert "Alice Alfa" in text
        assert "Ana Beta" in text
        assert "Carlos Beta" in text
        assert "Daniela Beta" not in text
        assert "Funcionario Secreto" not in text

    # Filial 2 existe apenas na Beta (20)
    html_b2 = consolidated_client.get("/asos", params={"scope": "all", "branch": "2"})
    assert html_b2.status_code == 200
    assert "Daniela Beta" in html_b2.text
    assert "Bruno Alfa" not in html_b2.text
    assert "Ana Beta" not in html_b2.text


def test_consolidated_filters_type_status_period_and_controle_view(consolidated_client):
    # Filtro de período: apenas TODAY .. TODAY + 15d -> Bruno Alfa (TODAY+10d) e Ana Beta (TODAY+5d)
    params_period = {
        "scope": "all",
        "expiration_from": TODAY.isoformat(),
        "expiration_to": (TODAY + timedelta(days=15)).isoformat(),
    }
    html_p = consolidated_client.get("/asos", params=params_period)
    pdf_p = consolidated_client.get("/asos.pdf", params=params_period)
    assert html_p.status_code == pdf_p.status_code == 200
    for text in (html_p.text, _pdf_text(pdf_p.content)):
        assert "Ana Beta" in text
        assert "Bruno Alfa" in text
        assert "Carlos Beta" not in text
        assert "Daniela Beta" not in text
        assert "Alice Alfa" not in text

    # Filtro de situação: vencido -> apenas Bruno Alfa (2024/12/05)
    html_s = consolidated_client.get("/asos", params={"scope": "all", "status": "vencido"})
    assert html_s.status_code == 200
    assert "Bruno Alfa" in html_s.text
    assert "Ana Beta" not in html_s.text

    # Filtro de tipo consolidado: Admissional (só existe na Beta)
    adm_key = encode_type_key("Admissional")
    html_t = consolidated_client.get("/asos", params={"scope": "all", "type_key": adm_key})
    assert html_t.status_code == 200
    assert "Daniela Beta" in html_t.text
    assert "Bruno Alfa" not in html_t.text

    # Visualização Controle atual: mantém apenas o exame mais recente por vínculo/tipo
    html_ctrl = consolidated_client.get("/asos", params={"scope": "all", "view": "controle"})
    assert html_ctrl.status_code == 200
    assert "05/12/2026" not in html_ctrl.text  # antigo de Bruno Alfa removido
    assert "25/12/2026" in html_ctrl.text      # mais recente de Bruno Alfa mantido


def test_consolidated_controle_view_no_identity_collision_across_companies():
    class CollisionSource:
        def companies(self):
            return [{"id": 1, "name": "Empresa Um"}, {"id": 2, "name": "Empresa Dois"}]

        def certificates(self):
            # Mesmo tuple id[:2] = (10, 1) propositalmente em empresas diferentes
            return [
                {
                    "id": (10, 1),
                    "company_id": 1,
                    "company": "Empresa Um",
                    "employee": "Mesmo Nome",
                    "type": "Periódico",
                    "exam_date": date(2025, 1, 1),
                    "expiration": TODAY + timedelta(days=10),
                    "functional_status": "ativo",
                },
                {
                    "id": (10, 1),
                    "company_id": 2,
                    "company": "Empresa Dois",
                    "employee": "Mesmo Nome",
                    "type": "Periódico",
                    "exam_date": date(2025, 6, 1),
                    "expiration": TODAY + timedelta(days=20),
                    "functional_status": "ativo",
                },
            ]

    selected = web.select_asos(CollisionSource(), scope="all", view="controle", today=TODAY)
    assert [row["company_id"] for row in selected] == [2, 1]


def test_consolidated_pdf_respects_global_limit(consolidated_client, monkeypatch):
    limited = replace(data_limits(), pdf_rows=2)
    monkeypatch.setattr(
        "integracao_bd_dominio.pdf_reports.data_limits",
        lambda: limited,
    )
    resp = consolidated_client.get("/asos.pdf", params={"scope": "all"})
    assert resp.status_code == 413
    assert "limite" in resp.text.lower()


def test_individual_behavior_preserved_and_invalid_scope_rejected(consolidated_client):
    # Sem scope=all e sem company -> vazio (comportamento individual preservado)
    empty_html = consolidated_client.get("/asos")
    assert empty_html.status_code == 200
    assert "Selecione uma empresa para consultar" in empty_html.text

    # Com company=10 sem scope=all -> apenas Alfa Comércio na tabela
    single_html = consolidated_client.get("/asos", params={"company": "10"})
    assert single_html.status_code == 200
    tbody = single_html.text.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    assert "Alfa Comércio" in tbody
    assert "Beta Serviços" not in tbody

    # Escopo inválido -> 422
    bad_scope = consolidated_client.get("/asos", params={"scope": "invalid"})
    assert bad_scope.status_code == 422


def test_consolidated_hides_company_selector_while_individual_preserves_it(consolidated_client):
    consolidated_html = consolidated_client.get("/asos", params={"scope": "all"})
    assert consolidated_html.status_code == 200
    assert 'name="company"' not in consolidated_html.text
    assert 'name="scope" value="all"' in consolidated_html.text
    assert "Todas as empresas autorizadas" in consolidated_html.text

    individual_html = consolidated_client.get("/asos")
    assert individual_html.status_code == 200
    assert 'name="company"' in individual_html.text
    assert 'href="/asos?scope=all"' in individual_html.text
