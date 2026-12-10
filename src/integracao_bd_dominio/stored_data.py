"""Adaptador de leitura do snapshot ativo para o contrato do painel."""

from datetime import UTC, date, datetime

from integracao_bd_dominio.company_identity import company_sort_key
from integracao_bd_dominio.report_rules import functional_status
from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio.provenance import Freshness, SnapshotMetadata, SourceKind, resolve_metadata
from integracao_bd_dominio.snapshots import _LOADED_EXTRAS, load_snapshot, validate_snapshot


def _date(value):
    return date.fromisoformat(value) if value else None


class StoredSource:
    def __init__(self, path, *, snapshot=None, pinned=False, allow_v3=False):
        self.path = path
        self._pinned = pinned
        self._pinned_snapshot = snapshot
        self._allow_v3 = allow_v3 is True
        self._validated = False
        self._memo = {}

    def _snapshot(self):
        value = self._pinned_snapshot if self._pinned else load_snapshot(self.path, allow_v3=self._allow_v3)
        if self._pinned and value is not None and value.get("version") == 3:
            if not self._allow_v3:
                raise ValueError("Versão de snapshot incompatível")
            if not self._validated:  # a versão fixada é imutável: valida uma vez por requisição
                validate_snapshot({k: v for k, v in value.items() if k not in _LOADED_EXTRAS}, allow_v3=True)
                self._validated = True
        return value

    def _derived(self, key, build):
        """Resultado derivado da versão fixada, calculado uma vez; sem fixação, sempre recalculado."""
        if not self._pinned:
            return build()
        if key not in self._memo:
            self._memo[key] = build()
        return self._memo[key]

    def for_request(self):
        """Fixa uma versão para todos os métodos usados na mesma resposta."""
        return StoredSource(self.path, snapshot=self._snapshot(), pinned=True, allow_v3=self._allow_v3)

    def companies(self):
        snapshot = self._snapshot()
        return (
            sorted(
                ({"id": row["codi_emp"], "name": row["nome_emp"], **({"cnpj": row["cnpj"]} if "cnpj" in row else {})}
                 for row in snapshot["companies"]),
                key=company_sort_key,
            )
            if snapshot
            else []
        )

    def snapshot_metadata(self):
        """Lê somente os escalares da versão já fixada para esta requisição."""
        if not self._pinned:
            raise ValueError("Metadados exigem uma versão fixada")
        snapshot = self._pinned_snapshot
        return SnapshotMetadata.from_snapshot(snapshot) if snapshot is not None else None

    def branch_ids(self, company):
        snapshot = self._snapshot()
        if not snapshot:
            return set()
        return {row["i_filiais"] for row in snapshot["employees"]
                if row["codi_emp"] == company and type(row.get("i_filiais")) is int}

    def vacations(self):
        snapshot = self._snapshot()
        if not snapshot:
            return []
        companies = {row["codi_emp"]: row["nome_emp"] for row in snapshot["companies"]}
        cnpjs = {row["codi_emp"]: row.get("cnpj") for row in snapshot["companies"]}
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
                "company_cnpj": cnpjs[row["codi_emp"]],
                "branch_id": employees[(row["codi_emp"], row["i_empregados"])].get("i_filiais"),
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
        cnpjs = {row["codi_emp"]: row.get("cnpj") for row in snapshot["companies"]}
        employees = {
            (row["codi_emp"], row["i_empregados"]): row for row in snapshot["employees"]
        }
        return [
            {
                "id": (
                    row["codi_emp"],
                    row["i_empregados"],
                    *((row["fonte_aso"], row["id_aso_origem"]) if snapshot["version"] == 3 else (row["i_atestado_ocupacional"],)),
                ),
                **({"fonte_aso": row["fonte_aso"]} if snapshot["version"] == 3 else {}),
                "company_id": row["codi_emp"],
                "company": companies[row["codi_emp"]],
                "company_cnpj": cnpjs[row["codi_emp"]],
                "branch_id": employees[(row["codi_emp"], row["i_empregados"])].get("i_filiais"),
                "employee": employees[(row["codi_emp"], row["i_empregados"])]["nome"],
                "functional_status": functional_status(
                    employees[(row["codi_emp"], row["i_empregados"])][
                        "situacao_funcional"
                    ]
                ),
                "type": row["tipo"],
                "exam_date": _date(row.get("data")),
                "expiration": _date(row["data_vencimento"]),
            }
            for row in snapshot["certificates"]
        ]

    def _company_states(self):
        snapshot = self._snapshot()
        return self._derived("states", lambda: (
            {row["codi_emp"]: row for row in snapshot.get("company_state", [])} if snapshot else {}))

    def _employee_counts(self):
        """Funcionários e classificações desconhecidas por empresa, em uma só passagem."""
        snapshot = self._snapshot()

        def build():
            total, unknown, invalid = {}, {}, set()
            for row in snapshot["employees"] if snapshot else ():
                code = row["codi_emp"]
                total[code] = total.get(code, 0) + 1
                try:
                    if functional_status(row["situacao_funcional"]) == "desconhecida":
                        unknown[code] = unknown.get(code, 0) + 1
                except ValueError:
                    invalid.add(code)  # a falha fica confinada à empresa; só quem a consultar a recebe
            return total, unknown, invalid

        return self._derived("counts", build)

    def unknown_employee_counts(self, companies=None):
        """Mapa empresa -> funcionários de situação desconhecida (ausente = 0).

        Falha fechada (ValueError) somente se uma das empresas pedidas (todas, sem filtro)
        tiver situação funcional inválida: o isolamento de falhas é o da varredura por empresa.
        """
        _, unknown, invalid = self._employee_counts()
        if invalid & (set(companies) if companies is not None else invalid):
            raise ValueError("Situação funcional não validada")
        return dict(unknown)

    def company_metadata(self, companies):
        """Metadados da empresa menos recente entre as indicadas; None sem estado por empresa confiável."""
        snapshot = self._snapshot()
        states = self._company_states()
        companies = list(companies)
        if not snapshot or not companies or any(code not in states for code in companies):
            return None
        oldest = min((states[code] for code in companies),
                     key=lambda row: (datetime.fromisoformat(row["imported_at"]),
                                      datetime.fromisoformat(row["generated_at"])))
        return SnapshotMetadata.from_snapshot({
            **snapshot, "snapshot_id": oldest["snapshot_id"],
            "generated_at": oldest["generated_at"], "imported_at": oldest["imported_at"]})

    def company_status_rows(self, companies):
        """Última atualização válida e contagem de funcionários por empresa (estado vazio ≠ desatualizado)."""
        snapshot = self._snapshot()
        states = self._company_states()
        if not snapshot or not states:
            return []
        names = {row["codi_emp"]: row["nome_emp"] for row in snapshot["companies"]}
        cnpjs = {row["codi_emp"]: row.get("cnpj") for row in snapshot["companies"]}
        totals = self._employee_counts()[0]
        return [
            {"id": code, "name": names.get(code, ""), "cnpj": cnpjs.get(code), "snapshot_id": states[code]["snapshot_id"],
             "generated_at": states[code]["generated_at"], "imported_at": states[code]["imported_at"],
             "employees": totals.get(code, 0)}
            for code in companies if code in states
        ]

    def last_sync(self):
        snapshot = self._snapshot()
        return snapshot["imported_at"] if snapshot else None

    def unknown_employee_count(self, *, company=None):
        unknown = self.unknown_employee_counts(None if company is None else (company,))
        return sum(unknown.values()) if company is None else unknown.get(company, 0)

    def update_state(self):
        snapshot = self._snapshot()
        if not snapshot:
            return "Ainda não importado"
        try:
            metadata = SnapshotMetadata.from_snapshot(snapshot)
            state = resolve_metadata(SourceKind.SQLITE, metadata, None, now=datetime.now(UTC),
                                     future_seconds=data_limits().future_seconds).freshness
        except (TypeError, ValueError):
            return "Divergência de relógio"
        if state is Freshness.INCONSISTENT:
            return "Divergência de relógio"
        if state in (Freshness.STALE, Freshness.FAILED_STALE):
            return "Dados desatualizados"
        if state is Freshness.FAILED:
            return "Falha local de importação"
        if state is Freshness.UNCONFIRMED:
            return "Ainda não importado"
        return "Atualizado"
