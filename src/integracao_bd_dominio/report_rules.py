"""Regras de apresentação independentes da origem dos dados."""

import calendar
from datetime import date, datetime, timedelta
import math

FUNCTIONAL_STATUSES = frozenset({"ativo", "afastado", "desligado", "desconhecida"})
UNKNOWN_EXPIRED_STATUS = "situação funcional desconhecida"
OPEN_VACATION_STATUS_CODE = 1
CLOSED_VACATION_STATUS_CODES = frozenset({3})
ASO_VIEW_MODES = frozenset({"historico", "controle"})
ASO_SCOPES = frozenset({"all"})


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


def normalize_aso_scope(value) -> str:
    if value is None or value == "":
        return ""
    if type(value) is not str or value not in ASO_SCOPES:
        raise ValueError("Escopo de consulta de ASO inválido")
    return value


def normalize_aso_view(value) -> str:
    if value is None or value == "":
        return "historico"
    if type(value) is not str or value not in ASO_VIEW_MODES:
        raise ValueError("Modo de visualização de ASO inválido")
    return value


def select_latest_aso_per_type(rows, *, type_identity_fn):
    """Seleciona o exame mais recente por vínculo e mesmo tipo, sem presumir equivalência entre tipos."""
    latest: dict[tuple, dict] = {}
    for row in rows:
        raw_id = row.get("id")
        if isinstance(raw_id, tuple) and len(raw_id) >= 2:
            employee_key = (row.get("company_id"), raw_id[:2])
        else:
            employee_key = (row.get("company_id"), row.get("employee"))
        group_key = (employee_key, type_identity_fn(row.get("type")))
        exam_date = row.get("exam_date")
        expiration = row.get("expiration")
        sort_key = (
            exam_date if _is_valid_date(exam_date) else date.min,
            expiration if _is_valid_date(expiration) else date.min,
            str(raw_id),
        )
        current = latest.get(group_key)
        if current is None or sort_key > current[0]:
            latest[group_key] = (sort_key, row)
    selected_ids = {id(item[1]) for item in latest.values()}
    return [row for row in rows if id(row) in selected_ids]


def vacation_group(row):
    """Usa apenas programação explícita; ausência no snapshot não infere ausência na origem."""
    programming = row.get("programming")
    if programming and programming != "A definir":
        return "Programadas"
    return "Usufruto não classificado"


def _is_valid_date(value) -> bool:
    return isinstance(value, date) and not isinstance(value, datetime)


def _is_non_negative_number(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _normalize_number(value: float | int) -> int | float:
    rounded = round(float(value), 4)
    if rounded.is_integer():
        return int(rounded)
    return rounded


def vacation_period_is_operational(row) -> bool:
    """Seleciona períodos operacionais: exclui desligados e períodos sabidamente encerrados (SITUACAO=3).

    Códigos desconhecidos permanecem visíveis de forma conservadora (sem cálculo de saldo/proporcionalidade).
    """
    if functional_status(row.get("functional_status")) == "desligado":
        return False
    original_status = row.get("original_status")
    if type(original_status) is int and original_status in CLOSED_VACATION_STATUS_CODES:
        return False
    return True


def vacation_deadline_status(row, reference_date: date) -> str:
    """Classifica o prazo concessivo (limite para gozo) em relação à data-base."""
    deadline = row.get("deadline")
    if not _is_valid_date(deadline) or not _is_valid_date(reference_date):
        return "informação ausente"
    if deadline < reference_date:
        return "prazo vencido"
    if deadline <= reference_date + timedelta(days=40):
        return "próximas do prazo"
    return "no prazo"


def vacation_avos(row, reference_date: date) -> int | None:
    """Calcula avos adquiridos (0..12) entre period_start e min(period_end, reference_date)."""
    start = row.get("period_start")
    end_limit = row.get("period_end")
    if not _is_valid_date(start) or not _is_valid_date(reference_date):
        return None
    if reference_date < start:
        return 0
    if _is_valid_date(end_limit):
        if end_limit < start:
            return None
        end = min(end_limit, reference_date)
    else:
        end = reference_date

    avos = 0
    cursor_year, cursor_month = start.year, start.month
    while True:
        last_day = calendar.monthrange(cursor_year, cursor_month)[1]
        m_start = date(cursor_year, cursor_month, min(start.day, last_day))
        if m_start > end:
            break
        next_month = cursor_month + 1
        next_year = cursor_year + (1 if next_month > 12 else 0)
        if next_month > 12:
            next_month = 1
        next_last = calendar.monthrange(next_year, next_month)[1]
        m_end_exclusive = date(next_year, next_month, min(start.day, next_last))
        effective_end = min(end, date.fromordinal(m_end_exclusive.toordinal() - 1))
        if (effective_end - m_start).days + 1 >= 15:
            avos += 1
        if avos >= 12 or effective_end >= end:
            break
        cursor_year, cursor_month = next_year, next_month
    return min(avos, 12)


_UNSET = object()


def vacation_proportional_days(row, reference_date: date, *, avos=_UNSET) -> int | float | None:
    """Calcula dias proporcionais na data-base apenas para situação homologada (SITUACAO=1).

    `avos` permite reutilizar o valor de vacation_avos já calculado para a mesma
    linha e data-base (PERF-01A); omitido, é calculado aqui, como antes.
    """
    if row.get("original_status") != OPEN_VACATION_STATUS_CODE:
        return None
    entitled = row.get("days_entitled")
    if not _is_non_negative_number(entitled):
        return None
    if avos is _UNSET:
        avos = vacation_avos(row, reference_date)
    if avos is None:
        return None
    return _normalize_number((float(entitled) * avos) / 12.0)


def vacation_remaining_days(row) -> int | float | None:
    """Calcula saldo restante de forma conservadora (apenas SITUACAO=1 e números consistentes)."""
    if row.get("original_status") != OPEN_VACATION_STATUS_CODE:
        return None
    entitled = row.get("days_entitled")
    taken = row.get("days_taken")
    bonus = row.get("days_bonus")
    if not (
        _is_non_negative_number(entitled)
        and _is_non_negative_number(taken)
        and _is_non_negative_number(bonus)
    ):
        return None
    used = float(taken) + float(bonus)
    if used > float(entitled):
        return None
    return _normalize_number(float(entitled) - used)
