"""Regras de apresentação independentes da origem dos dados."""

from datetime import timedelta

FUNCTIONAL_STATUSES = frozenset({"ativo", "afastado", "desligado", "desconhecida"})
UNKNOWN_EXPIRED_STATUS = "situação funcional desconhecida"


def functional_status(value):
    """Converte o nulo legado em desconhecida, sem interpretar códigos externos."""
    if value is None:
        return "desconhecida"
    if type(value) is not str or value not in FUNCTIONAL_STATUSES:
        raise ValueError("Situação funcional não validada")
    return value


def eligible_for_overdue_aso(value):
    return functional_status(value) in {"ativo", "afastado"}


def aso_status(row, today):
    state = functional_status(row.get("functional_status"))
    expiration = row.get("expiration")
    if expiration is None:
        return "informação ausente"
    if expiration < today:
        if eligible_for_overdue_aso(state):
            return "vencido"
        if state == "desconhecida":
            return UNKNOWN_EXPIRED_STATUS
        return "fora do relatório de vencidos"
    if expiration <= today + timedelta(days=30):
        return "próximo do vencimento"
    return "no prazo"


def vacation_group(row):
    """Usa apenas programação explícita; dias gozados não classificam usufruto."""
    programming = row.get("programming")
    if programming and programming != "A definir":
        return "Programadas"
    return "Usufruto não classificado"
