"""Regras de apresentação independentes da origem dos dados."""

from datetime import date, datetime, timedelta

FUNCTIONAL_STATUSES = frozenset({"ativo", "afastado", "desligado", "desconhecida"})
UNKNOWN_EXPIRED_STATUS = "situação funcional desconhecida"


def validate_full_aso_mode(value):
    """Não habilita operação integral antes da homologação da origem."""
    if value not in (None, "no"):
        raise ValueError("Operação integral de ASO ainda não homologada")


def functional_status(value):
    """Converte o nulo legado em desconhecida, sem interpretar códigos externos."""
    if value is None:
        return "desconhecida"
    if type(value) is not str or value not in FUNCTIONAL_STATUSES | {"ferias"}:
        raise ValueError("Situação funcional não validada")
    return value


def eligible_for_operational_aso(value):
    """Restringe todo relatório operacional aos estados funcionais validados."""
    if value == "ferias":
        return True
    return functional_status(value) in {"ativo", "afastado"}


def eligible_for_overdue_aso(value):
    return eligible_for_operational_aso(value)


def aso_status(row, today):
    expiration = row.get("expiration")
    if not isinstance(expiration, date) or isinstance(expiration, datetime):
        return "Sem data — revisar"
    if expiration < today:
        return "vencido"
    if expiration == today:
        return "vence hoje"
    if expiration <= today + timedelta(days=30):
        return "próximo do vencimento"
    return "fora da janela"


def vacation_group(row):
    """Usa apenas programação explícita; dias gozados não classificam usufruto."""
    programming = row.get("programming")
    if programming and programming != "A definir":
        return "Programadas"
    return "Usufruto não classificado"
