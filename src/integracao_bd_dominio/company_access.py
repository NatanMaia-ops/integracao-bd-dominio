"""Política explícita por identidade, independente dos dados importados."""

import json


def parse_company_access(raw):
    """Uma configuração ausente, ambígua ou inválida nega todo acesso."""
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("identidade duplicada")
            result[key] = value
        return result

    try:
        data = json.loads(raw, object_pairs_hook=unique_pairs)
        if type(data) is not dict or not data:
            return {}
        policy = {}
        for principal, ids in data.items():
            if (type(principal) is not str or not principal or principal != principal.strip()
                    or type(ids) is not list or not ids
                    or any(type(item) is not int or item < 0 for item in ids)
                    or len(set(ids)) != len(ids)):
                return {}
            policy[principal] = frozenset(ids)
        return policy
    except (TypeError, ValueError, RecursionError):
        return {}


class AuthorizedSource:
    """Expõe exclusivamente linhas de empresas da política da identidade."""

    def __init__(self, source, allowed):
        self._source = source
        self._allowed = allowed

    def companies(self):
        if not self._allowed:
            return []
        return [row for row in self._source.companies()
                if type(row.get("id")) is int and row["id"] in self._allowed]

    def vacations(self):
        permitted = {row["id"] for row in self.companies()}
        if not permitted:
            return []
        return [row for row in self._source.vacations()
                if type(row.get("company_id")) is int and row["company_id"] in permitted]

    def branch_ids(self, company):
        if type(company) is not int or company not in {row["id"] for row in self.companies()}:
            return set()
        if hasattr(self._source, "branch_ids"):
            return {value for value in self._source.branch_ids(company) if type(value) is int}
        return {row["branch_id"] for row in self.vacations() + self.certificates()
                if row["company_id"] == company and type(row.get("branch_id")) is int}

    def certificates(self):
        permitted = {row["id"] for row in self.companies()}
        if not permitted:
            return []
        return [row for row in self._source.certificates()
                if type(row.get("company_id")) is int and row["company_id"] in permitted]

    def unknown_employee_count(self, *, company=None):
        from integracao_bd_dominio.stored_data import StoredSource
        from integracao_bd_dominio.report_rules import functional_status

        permitted = {row["id"] for row in self.companies()}
        if company is not None:
            permitted &= {company}
        if isinstance(self._source, StoredSource):
            unknown = self._source.unknown_employee_counts(permitted)
            return sum(unknown.get(key, 0) for key in permitted)
        return len({row["id"][:2] for row in self.certificates()
                    if row["company_id"] in permitted
                    and functional_status(row.get("functional_status")) == "desconhecida"})
