"""Regras F1 com dados sintéticos e data de referência fixa."""

from datetime import date, datetime, timedelta

import pytest

from integracao_bd_dominio.report_rules import aso_status, eligible_for_operational_aso
from integracao_bd_dominio.aso_types import ASOTypeFilterError
from integracao_bd_dominio.web import select_asos

TODAY = date(2026, 1, 15)


@pytest.mark.parametrize("state,expected", [("ativo", True), ("ferias", True), ("afastado", True), ("desligado", False), ("desconhecida", False), (None, False)])
def test_eligibility(state, expected):
    assert eligible_for_operational_aso(state) is expected


@pytest.mark.parametrize("expiration,expected", [
    (TODAY - timedelta(days=1), "vencido"), (TODAY, "vence hoje"),
    (TODAY + timedelta(days=1), "próximo do vencimento"),
    (TODAY + timedelta(days=30), "próximo do vencimento"),
    (TODAY + timedelta(days=31), "fora da janela"),
    (None, "Sem data — revisar"), ("inválida", "Sem data — revisar"),
    (datetime(2026, 1, 15), "Sem data — revisar"),
])
def test_expiration(expiration, expected):
    assert aso_status({"expiration": expiration}, TODAY) == expected


def test_company_selection_is_required_and_applied_before_classification():
    class Source:
        def companies(self):
            return [{"id": 1}, {"id": 2}]

        def certificates(self):
            return [
                {"company_id": 1, "functional_status": "ferias", "type": "A", "expiration": TODAY},
                {"company_id": 2, "functional_status": "desconhecida", "type": "B", "expiration": TODAY},
                {"company_id": 3, "functional_status": "ativo", "type": "C", "expiration": TODAY},
            ]

    source = Source()
    assert select_asos(source, today=TODAY) == []
    assert select_asos(source, company=3, today=TODAY) == []
    selected = select_asos(source, company=1, today=TODAY)
    assert len(selected) == 1 and selected[0]["status"] == "vence hoje"
    assert select_asos(source, company=2, today=TODAY) == []


def test_invalid_type_key_is_rejected_even_without_company():
    class Source:
        def companies(self):
            return [{"id": 1}]

        def certificates(self):
            pytest.fail("Seleção ausente não deve ler os ASOs")

    with pytest.raises(ASOTypeFilterError):
        select_asos(Source(), type_key="inválido", today=TODAY)
