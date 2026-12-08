"""Testes sintéticos das regras funcionais de Férias (piloto empresa 6, data-base 2026-11-30)."""
from __future__ import annotations

from datetime import date
from io import BytesIO
import re
import secrets
from uuid import uuid4

from fastapi.testclient import TestClient
from pypdf import PdfReader

from integracao_bd_dominio.report_rules import (
    vacation_avos,
    vacation_deadline_status,
    vacation_period_is_operational,
    vacation_proportional_days,
    vacation_remaining_days,
)
from integracao_bd_dominio.snapshots import import_snapshot
from integracao_bd_dominio.stored_data import StoredSource
from integracao_bd_dominio.web import create_app, select_vacations


def _pdf_text(response) -> str:
    assert response.status_code == 200
    assert response.content.startswith(b"%PDF-")
    reader = PdfReader(BytesIO(response.content))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def _signed_client(monkeypatch, source):
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.setenv("IBD_WEB_USER", "demo_ferias")
    monkeypatch.setenv("IBD_WEB_PASSWORD", "senha_sintetica_forte")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", secrets.token_urlsafe(48))
    monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", '{"demo_ferias":[6]}')
    client = TestClient(create_app(source), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    csrf = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(1)
    assert client.post(
        "/login",
        data={"user": "demo_ferias", "password": "senha_sintetica_forte", "csrf": csrf},
        follow_redirects=False,
    ).status_code == 303
    return client


def test_five_pilot_cases_and_historical_preservation(tmp_path, monkeypatch):
    """Reproduz os 5 períodos SITUACAO=1 da empresa 6 em 2026-11-30 e preserva os 17 históricos no SQLite."""
    db = tmp_path / "pilot_emp6.sqlite3"
    employees = [
        {"codi_emp": 6, "i_empregados": i, "i_filiais": 1, "nome": f"Empregado Sintetico {i}", "situacao_funcional": "ativo"}
        for i in range(1, 6)
    ] + [
        {"codi_emp": 6, "i_empregados": 99, "i_filiais": 1, "nome": "Desligado Sintetico", "situacao_funcional": "desligado"},
        {"codi_emp": 7, "i_empregados": 1, "i_filiais": 1, "nome": "Outra Empresa", "situacao_funcional": "ativo"},
    ]
    # 5 períodos em aberto (SITUACAO=1) reproduzindo exatamente avos 9, 9, 9, 6, 0 em 2026-11-30
    open_periods = [
        (1, 10, "2026-03-01", "2027-02-28", "2028-02-28"),
        (2, 10, "2026-03-01", "2027-02-28", "2028-02-28"),
        (3, 10, "2026-03-01", "2027-02-28", "2028-02-28"),
        (4, 10, "2026-06-01", "2027-05-31", "2028-05-31"),
        (5, 10, "2026-11-20", "2027-11-19", "2028-11-19"),
    ]
    vacations = [
        {
            "codi_emp": 6,
            "i_empregados": emp,
            "i_ferias_aquisitivos": seq,
            "data_inicio": ini,
            "data_fim": fim,
            "limite_para_gozo": lim,
            "situacao": 1,
            "dias_direito": 30,
            "dias_gozados": 0,
            "dias_abono": 0,
        }
        for emp, seq, ini, fim, lim in open_periods
    ]
    # 17 períodos históricos fechados (SITUACAO=3) + 1 de desligado (SITUACAO=1) + 1 de outra empresa
    for idx in range(1, 18):
        vacations.append({
            "codi_emp": 6,
            "i_empregados": ((idx - 1) % 5) + 1,
            "i_ferias_aquisitivos": 100 + idx,
            "data_inicio": "2024-03-01",
            "data_fim": "2025-02-28",
            "limite_para_gozo": "2026-02-28",
            "situacao": 3,
            "dias_direito": 30,
            "dias_gozados": 30,
            "dias_abono": 0,
        })
    vacations.append({
        "codi_emp": 6, "i_empregados": 99, "i_ferias_aquisitivos": 1,
        "data_inicio": "2026-03-01", "data_fim": "2027-02-28", "limite_para_gozo": "2028-02-28",
        "situacao": 1, "dias_direito": 30, "dias_gozados": 0, "dias_abono": 0,
    })
    vacations.append({
        "codi_emp": 7, "i_empregados": 1, "i_ferias_aquisitivos": 1,
        "data_inicio": "2026-03-01", "data_fim": "2027-02-28", "limite_para_gozo": "2028-02-28",
        "situacao": 1, "dias_direito": 30, "dias_gozados": 0, "dias_abono": 0,
    })

    snapshot = {
        "snapshot_id": str(uuid4()),
        "version": 3,
        "generated_at": "2026-12-08T10:00:00+00:00",
        "fonte_aso": "atestados_ocupacionais",
        "companies": [{"codi_emp": 6, "nome_emp": "Empresa Piloto 6"}, {"codi_emp": 7, "nome_emp": "Empresa Isolada 7"}],
        "employees": employees,
        "vacations": vacations,
        "certificates": [],
    }
    import_snapshot(db, snapshot, allow_v3=True)
    source = StoredSource(db, allow_v3=True)

    # Persistência preserva todos os 22+ períodos; seleção operacional retorna exatamente os 5 abertos da empresa 6.
    assert len([v for v in source.vacations() if v["company_id"] == 6]) == 23
    ref = date(2026, 11, 30)
    selected = select_vacations(source, company=6, reference_date=ref)
    assert len(selected) == 5
    assert [r["avos"] for r in selected] == [9, 9, 9, 6, 0]
    assert [r["proportional_days"] for r in selected] == [22.5, 22.5, 22.5, 15, 0]
    assert [r["days_remaining"] for r in selected] == [30, 30, 30, 30, 30]
    assert all(r["status"] == "no prazo" for r in selected)

    # Equivalência HTML e PDF com data-base explícita e isolamento da empresa 7
    client = _signed_client(monkeypatch, source)
    html = client.get("/vacations?company=6&reference_date=2026-11-30").text
    assert "Outra Empresa" not in html
    assert "Desligado Sintetico" not in html
    assert "22.5" in html and "15" in html and "30" in html

    pdf_resp = client.get("/vacations.pdf?company=6&reference_date=2026-11-30")
    pdf_txt = _pdf_text(pdf_resp)
    assert "Data-base: 30/11/2026" in pdf_txt
    assert "22.5" in pdf_txt and "15" in pdf_txt
    assert "Outra Empresa" not in pdf_txt


def test_conservative_balance_deadlines_and_unknown_statuses():
    # Gozo parcial e abono válidos em SITUACAO=1
    assert vacation_remaining_days({"original_status": 1, "days_entitled": 30, "days_taken": 10, "days_bonus": 0}) == 20
    assert vacation_remaining_days({"original_status": 1, "days_entitled": 30, "days_taken": 15, "days_bonus": 10}) == 5
    assert vacation_remaining_days({"original_status": 1, "days_entitled": 30, "days_taken": 20, "days_bonus": 10}) == 0

    # Inconsistências, nulos e situações não homologadas -> None (Não calculado)
    assert vacation_remaining_days({"original_status": 1, "days_entitled": 30, "days_taken": 25, "days_bonus": 10}) is None
    assert vacation_remaining_days({"original_status": 1, "days_entitled": 30, "days_taken": -1, "days_bonus": 0}) is None
    assert vacation_remaining_days({"original_status": 1, "days_entitled": None, "days_taken": 0, "days_bonus": 0}) is None
    assert vacation_remaining_days({"original_status": None, "days_entitled": 30, "days_taken": 0, "days_bonus": 0}) is None
    assert vacation_remaining_days({"original_status": 3, "days_entitled": 30, "days_taken": 30, "days_bonus": 0}) is None
    assert vacation_remaining_days({"original_status": "CODIGO_X", "days_entitled": 30, "days_taken": 0, "days_bonus": 0}) is None

    # Elegibilidade operacional: SITUACAO=3 excluída; SITUACAO=1 incluída; desligado excluído;
    # códigos desconhecidos (ex.: 2, 99) permanecem visíveis de forma conservadora (sem cálculo).
    assert vacation_period_is_operational({"functional_status": "ativo", "original_status": 1}) is True
    assert vacation_period_is_operational({"functional_status": "afastado", "original_status": 1}) is True
    assert vacation_period_is_operational({"functional_status": "desconhecida", "original_status": 1}) is True
    assert vacation_period_is_operational({"functional_status": "ativo", "original_status": 2}) is True
    assert vacation_period_is_operational({"functional_status": "ativo", "original_status": 99}) is True
    assert vacation_period_is_operational({"functional_status": "ativo", "original_status": 3}) is False
    assert vacation_period_is_operational({"functional_status": "desligado", "original_status": 1}) is False
    assert vacation_remaining_days({"original_status": 2, "days_entitled": 30, "days_taken": 0, "days_bonus": 0}) is None
    assert vacation_proportional_days(
        {"original_status": 2, "days_entitled": 30, "period_start": date(2026, 3, 1), "period_end": date(2027, 2, 28)},
        date(2026, 11, 30),
    ) is None

    # Limites temporais de vencimento com data-base explícita
    ref = date(2026, 11, 30)
    assert vacation_deadline_status({"deadline": date(2026, 11, 29)}, ref) == "prazo vencido"
    assert vacation_deadline_status({"deadline": date(2026, 11, 30)}, ref) == "próximas do prazo"
    assert vacation_deadline_status({"deadline": date(2027, 1, 9)}, ref) == "próximas do prazo"
    assert vacation_deadline_status({"deadline": date(2027, 1, 10)}, ref) == "no prazo"
    assert vacation_deadline_status({"deadline": None}, ref) == "informação ausente"


def test_leap_year_and_partial_month_avos():
    # Ano bissexto 2024: 01/02/2024 a 29/02/2024 = 29 dias (>=15) -> 1 avo
    assert vacation_avos({"period_start": date(2024, 2, 1), "period_end": date(2025, 1, 31)}, date(2024, 2, 29)) == 1
    # 16/02/2024 a 29/02/2024 = 14 dias (<15) -> 0 avos
    assert vacation_avos({"period_start": date(2024, 2, 16), "period_end": date(2025, 2, 15)}, date(2024, 2, 29)) == 0
    # 29/02/2024 até 28/02/2025 -> 12 avos completos
    assert vacation_avos({"period_start": date(2024, 2, 29), "period_end": date(2025, 2, 28)}, date(2025, 2, 28)) == 12
    assert vacation_proportional_days(
        {"original_status": 1, "days_entitled": 30, "period_start": date(2024, 2, 29), "period_end": date(2025, 2, 28)},
        date(2025, 2, 28),
    ) == 30
