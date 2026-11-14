"""Fonte fictícia substituível pela sincronização futura."""

from datetime import date, timedelta
from typing import Protocol


class ReportSource(Protocol):
    def companies(self) -> list[dict]: ...
    def vacations(self) -> list[dict]: ...
    def certificates(self) -> list[dict]: ...
    def last_sync(self) -> str | None: ...


class DemoSource:
    def companies(self):
        return [
            {"id": 1, "name": "Empresa Exemplo A"},
            {"id": 2, "name": "Empresa Exemplo B"},
        ]

    def vacations(self):
        today = date.today()
        return [
            {
                "id": (1, 10, 1),
                "company_id": 1,
                "company": "Empresa Exemplo A",
                "employee": "Pessoa Fictícia A",
                "functional_status": "ativo",
                "period_start": today - timedelta(days=700),
                "period_end": today - timedelta(days=335),
                "deadline": today + timedelta(days=20),
                "programming": None,
            },
            {
                "id": (2, 20, 1),
                "company_id": 2,
                "company": "Empresa Exemplo B",
                "employee": "Pessoa Fictícia B",
                "functional_status": "desconhecida",
                "period_start": today - timedelta(days=500),
                "period_end": today - timedelta(days=135),
                "deadline": today + timedelta(days=80),
                "programming": "A definir",
            },
        ]

    def certificates(self):
        today = date.today()
        base = [
            (
                1,
                10,
                1,
                "Empresa Exemplo A",
                "Pessoa Fictícia A",
                "ativo",
                "Tipo fictício X",
                today - timedelta(days=1),
            ),
            (
                1,
                11,
                1,
                "Empresa Exemplo A",
                "Pessoa Fictícia C",
                "afastado",
                "Tipo fictício Y",
                today + timedelta(days=15),
            ),
            (
                2,
                20,
                1,
                "Empresa Exemplo B",
                "Pessoa Fictícia B",
                "desconhecida",
                "Tipo fictício X",
                None,
            ),
            (
                2,
                21,
                1,
                "Empresa Exemplo B",
                "Pessoa Fictícia D",
                "desligado",
                "Tipo fictício Y",
                today - timedelta(days=10),
            ),
        ]
        return [
            {
                "id": (company, employee_id, aso_id),
                "company_id": company,
                "company": name,
                "employee": employee,
                "functional_status": status,
                "type": kind,
                "expiration": expiration,
            }
            for company, employee_id, aso_id, name, employee, status, kind, expiration in base
        ]

    def last_sync(self):
        return None
