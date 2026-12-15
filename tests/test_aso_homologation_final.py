"""Testes sintéticos finais de homologação de ASOs (piloto empresa 6, data-base 2026-11-30)."""
from __future__ import annotations

from datetime import UTC, date, datetime
from io import BytesIO
import re
import secrets
from uuid import uuid4

from fastapi.testclient import TestClient
from pypdf import PdfReader

from integracao_bd_dominio import web
from integracao_bd_dominio.aso_types import type_identity, type_label
from integracao_bd_dominio.report_rules import normalize_aso_view, select_latest_aso_per_type
from integracao_bd_dominio.snapshots import import_snapshot
from integracao_bd_dominio.stored_data import StoredSource
from integracao_bd_dominio.web import create_app, select_asos

TODAY = date(2026, 11, 30)


def _pdf_text(response) -> str:
    assert response.status_code == 200
    assert response.content.startswith(b"%PDF-")
    reader = PdfReader(BytesIO(response.content))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def _signed_client(monkeypatch, source):
    class LocalDate(date):
        @classmethod
        def today(cls):
            return TODAY

    monkeypatch.setattr(web, "date", LocalDate)
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.setenv("IBD_WEB_USER", "demo_aso")
    monkeypatch.setenv("IBD_WEB_PASSWORD", "senha_sintetica_forte")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", secrets.token_urlsafe(48))
    monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", '{"demo_aso":[6]}')
    client = TestClient(create_app(source), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    csrf = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(1)
    assert (
        client.post(
            "/login",
            data={"user": "demo_aso", "password": "senha_sintetica_forte", "csrf": csrf},
            follow_redirects=False,
        ).status_code
        == 303
    )
    return client


def test_aso_type_labels_homologated_and_unknown_preserved():
    assert type_label(1) == "Admissional"
    assert type_label(2) == "Periódico"
    assert type_label(0) == "Código numérico: 0"
    assert type_label(99) == "Código numérico: 99"
    assert type_label("2") == 'Texto: "2"'
    assert type_label("") == "Texto vazio"
    assert type_label(None) == "Código não informado (ausente)"


def test_normalize_aso_view_and_same_type_succession():
    assert normalize_aso_view(None) == "historico"
    assert normalize_aso_view("historico") == "historico"
    assert normalize_aso_view("controle") == "controle"

    rows = [
        {"employee_key": (6, 4), "type": 2, "exam_date": date(2025, 5, 1), "expiration": date(2026, 5, 1), "id": (6, 4, 1)},
        {"employee_key": (6, 4), "type": 2, "exam_date": date(2026, 5, 10), "expiration": date(2027, 5, 10), "id": (6, 4, 2)},
        {"employee_key": (6, 1), "type": 1, "exam_date": date(2025, 2, 10), "expiration": date(2026, 2, 10), "id": (6, 1, 1)},
        {"employee_key": (6, 1), "type": 2, "exam_date": date(2026, 2, 15), "expiration": date(2027, 2, 15), "id": (6, 1, 2)},
    ]
    controlled = select_latest_aso_per_type(rows, type_identity_fn=type_identity)
    assert [row["id"] for row in controlled] == [(6, 4, 2), (6, 1, 1), (6, 1, 2)]


def test_pilot_nine_records_five_employees_modes_ui_pdf_and_isolation(tmp_path, monkeypatch):
    """Reproduz o piloto da empresa 6 (9 registros / 5 empregados: 4 vencidos + 5 futuros)."""
    db = tmp_path / "pilot_aso_emp6.sqlite3"
    employees = [
        {"codi_emp": 6, "i_empregados": i, "i_filiais": 1, "nome": f"Empregado ASO {i}", "situacao_funcional": "ativo"}
        for i in range(1, 6)
    ] + [
        {"codi_emp": 6, "i_empregados": 99, "i_filiais": 1, "nome": "Desligado ASO", "situacao_funcional": "desligado"},
        {"codi_emp": 7, "i_empregados": 1, "i_filiais": 1, "nome": "Outra Empresa ASO", "situacao_funcional": "ativo"},
    ]

    # 9 ASOs dos 5 empregados ativos da empresa 6: 4 históricos vencidos + 5 futuros
    asos_emp6 = [
        # Empregado 1: Admissional (vencido) + Periódico (futuro)
        (1, 1, 1, "2025-02-10", "2026-02-10"),
        (1, 2, 2, "2026-02-15", "2027-02-15"),
        # Empregado 2: Admissional (vencido) + Periódico (futuro)
        (2, 1, 1, "2025-03-01", "2026-03-01"),
        (2, 2, 2, "2026-03-05", "2027-03-05"),
        # Empregado 3: Admissional (vencido) + Periódico (futuro)
        (3, 1, 1, "2025-04-01", "2026-04-01"),
        (3, 2, 2, "2026-04-05", "2027-04-05"),
        # Empregado 4: dois Periódicos do mesmo tipo (1 vencido sucedido + 1 futuro)
        (4, 1, 2, "2025-05-01", "2026-05-01"),
        (4, 2, 2, "2026-05-10", "2027-05-10"),
        # Empregado 5: Admissional recente (futuro)
        (5, 1, 1, "2026-11-20", "2027-11-20"),
    ]
    asos = [
        {
            "codi_emp": 6,
            "i_empregados": emp,
            "fonte_aso": "atestados_ocupacionais",
            "id_aso_origem": idx,
            "tipo": tipo,
            "data": data_realizacao,
            "data_vencimento": vencimento,
        }
        for emp, idx, tipo, data_realizacao, vencimento in asos_emp6
    ] + [
        {
            "codi_emp": 6,
            "i_empregados": 99,
            "fonte_aso": "atestados_ocupacionais",
            "id_aso_origem": 1,
            "tipo": 1,
            "data": "2024-01-10",
            "data_vencimento": "2025-01-10",
        },
        {
            "codi_emp": 7,
            "i_empregados": 1,
            "fonte_aso": "atestados_ocupacionais",
            "id_aso_origem": 1,
            "tipo": 1,
            "data": "2026-01-10",
            "data_vencimento": "2027-01-10",
        },
    ]

    snapshot = {
        "snapshot_id": str(uuid4()),
        "version": 3,
        "generated_at": datetime.now(UTC).isoformat(),
        "fonte_aso": "atestados_ocupacionais",
        "companies": [
            {"codi_emp": 6, "nome_emp": "Empresa Piloto 6"},
            {"codi_emp": 7, "nome_emp": "Empresa Isolada 7"},
        ],
        "employees": employees,
        "certificates": asos,
        "vacations": [],
    }
    import_snapshot(db, snapshot, allow_v3=True)

    source = StoredSource(db, allow_v3=True)
    # Persistência integral preservada no SQLite (9 + 1 desligado + 1 empresa 7)
    all_persisted = source.certificates()
    assert len(all_persisted) == 11
    assert any(row["exam_date"] == date(2025, 2, 10) for row in all_persisted)

    # Padrão: Histórico completo (9 registros: 4 vencidos + 5 futuros)
    hist_rows = select_asos(source, company=6, today=TODAY)
    assert len(hist_rows) == 9
    assert sum(1 for r in hist_rows if r["status"] == "vencido") == 4
    assert sum(1 for r in hist_rows if r["status"] == "fora da janela") == 5
    assert all(type_label(r["type"]) in {"Admissional", "Periódico"} for r in hist_rows)

    # Controle atual: apenas sucessão no mesmo tipo (Empregado 4 reduz de 2 Periódicos para 1; Admissional vs Periódico preservados)
    ctrl_rows = select_asos(source, company=6, view="controle", today=TODAY)
    assert len(ctrl_rows) == 8
    assert sum(1 for r in ctrl_rows if r["status"] == "vencido") == 3
    assert sum(1 for r in ctrl_rows if r["status"] == "fora da janela") == 5
    emp4_ctrl = [r for r in ctrl_rows if r["employee"] == "Empregado ASO 4"]
    assert len(emp4_ctrl) == 1
    assert emp4_ctrl[0]["exam_date"] == date(2026, 5, 10)

    client = _signed_client(monkeypatch, source)

    # Painel consistente nos dois modos
    dash_hist = client.get("/?company=6")
    assert dash_hist.status_code == 200
    assert "Visualização de ASO" in dash_hist.text

    dash_ctrl = client.get("/?company=6&view=controle")
    assert dash_ctrl.status_code == 200
    assert 'value="controle" selected' in dash_ctrl.text

    # Tela HTML /asos nos dois modos
    asos_hist = client.get("/asos?company=6")
    assert asos_hist.status_code == 200
    assert "Realização" in asos_hist.text
    assert "Admissional" in asos_hist.text
    assert "Periódico" in asos_hist.text
    assert "10/02/2025" in asos_hist.text
    assert "01/05/2025" in asos_hist.text
    assert "20/11/2026" in asos_hist.text
    assert "Desligado ASO" not in asos_hist.text
    assert "Outra Empresa ASO" not in asos_hist.text

    asos_ctrl = client.get("/asos?company=6&view=controle")
    assert asos_ctrl.status_code == 200
    assert "01/05/2025" not in asos_ctrl.text
    assert "10/05/2026" in asos_ctrl.text

    # PDF consistente nos dois modos
    pdf_hist_text = _pdf_text(client.get("/asos.pdf?company=6"))
    assert "Realização" in pdf_hist_text
    assert "Admissional" in pdf_hist_text
    assert "Periódico" in pdf_hist_text
    assert "01/05/2025" in pdf_hist_text

    pdf_ctrl_text = _pdf_text(client.get("/asos.pdf?company=6&view=controle"))
    assert "01/05/2025" not in pdf_ctrl_text
    assert "10/05/2026" in pdf_ctrl_text

    # Validação de parâmetro inválido e isolamento por empresa
    assert client.get("/asos?company=6&view=invalido").status_code == 422
    isolated_html = client.get("/asos?company=7")
    assert isolated_html.status_code == 200
    assert "Outra Empresa ASO" not in isolated_html.text
    assert "Empresa Isolada 7" not in isolated_html.text
    assert "Empregado ASO" not in isolated_html.text
    isolated_pdf = _pdf_text(client.get("/asos.pdf?company=7"))
    assert "Outra Empresa ASO" not in isolated_pdf
    assert "Empresa Isolada 7" not in isolated_pdf
