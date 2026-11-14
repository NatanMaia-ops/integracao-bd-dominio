"""Adaptador de leitura do snapshot ativo para o contrato do painel."""

from datetime import UTC, date, datetime, timedelta

from integracao_bd_dominio.report_rules import functional_status
from integracao_bd_dominio.snapshots import load_snapshot, timestamp_is_future


def _date(value):
    return date.fromisoformat(value) if value else None


class StoredSource:
    def __init__(self, path, *, snapshot=None, pinned=False):
        self.path = path
        self._pinned = pinned
        self._pinned_snapshot = snapshot

    def _snapshot(self):
        return self._pinned_snapshot if self._pinned else load_snapshot(self.path)

    def for_request(self):
        """Fixa uma versão para todos os métodos usados na mesma resposta."""
        return StoredSource(self.path, snapshot=self._snapshot(), pinned=True)

    def companies(self):
        snapshot = self._snapshot()
        return (
            [
                {"id": row["codi_emp"], "name": row["nome_emp"]}
                for row in snapshot["companies"]
            ]
            if snapshot
            else []
        )

    def vacations(self):
        snapshot = self._snapshot()
        if not snapshot:
            return []
        companies = {row["codi_emp"]: row["nome_emp"] for row in snapshot["companies"]}
        employees = {
            (row["codi_emp"], row["i_empregados"]): row for row in snapshot["employees"]
        }
        return [
            {
                "id": (
                    row["codi_emp"],
                    row["i_empregados"],
                    row["i_ferias_aquisitivos"],
                ),
                "company_id": row["codi_emp"],
                "company": companies[row["codi_emp"]],
                "employee": employees[(row["codi_emp"], row["i_empregados"])]["nome"],
                "functional_status": functional_status(
                    employees[(row["codi_emp"], row["i_empregados"])][
                        "situacao_funcional"
                    ]
                ),
                "period_start": _date(row["data_inicio"]),
                "period_end": _date(row["data_fim"]),
                "deadline": _date(row["limite_para_gozo"]),
                "programming": None,
                "original_status": row.get("situacao"),
                "days_entitled": row.get("dias_direito"),
                "days_taken": row.get("dias_gozados"),
                "days_bonus": row.get("dias_abono"),
            }
            for row in snapshot["vacations"]
        ]

    def certificates(self):
        snapshot = self._snapshot()
        if not snapshot:
            return []
        companies = {row["codi_emp"]: row["nome_emp"] for row in snapshot["companies"]}
        employees = {
            (row["codi_emp"], row["i_empregados"]): row for row in snapshot["employees"]
        }
        return [
            {
                "id": (
                    row["codi_emp"],
                    row["i_empregados"],
                    row["i_atestado_ocupacional"],
                ),
                "company_id": row["codi_emp"],
                "company": companies[row["codi_emp"]],
                "employee": employees[(row["codi_emp"], row["i_empregados"])]["nome"],
                "functional_status": functional_status(
                    employees[(row["codi_emp"], row["i_empregados"])][
                        "situacao_funcional"
                    ]
                ),
                "type": row["tipo"] or "Código não informado",
                "expiration": _date(row["data_vencimento"]),
            }
            for row in snapshot["certificates"]
        ]

    def last_sync(self):
        snapshot = self._snapshot()
        return snapshot["imported_at"] if snapshot else None

    def unknown_employee_count(self, *, company=None):
        snapshot = self._snapshot()
        return (
            sum(
                (company is None or row["codi_emp"] == company)
                and functional_status(row["situacao_funcional"]) == "desconhecida"
                for row in snapshot["employees"]
            )
            if snapshot
            else 0
        )

    def update_state(self):
        snapshot = self._snapshot()
        if not snapshot:
            return "Ainda não importado"
        generated = datetime.fromisoformat(snapshot["generated_at"])
        if timestamp_is_future(snapshot["generated_at"]):
            return "Divergência de relógio"
        if datetime.now(UTC) - generated.astimezone(UTC) > timedelta(days=2):
            return "Dados desatualizados"
        return "Atualizado"
