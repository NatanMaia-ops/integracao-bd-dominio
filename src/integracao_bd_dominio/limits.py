"""Limites de recursos compartilhados pelo extrator, importador e painel."""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class DataLimits:
    snapshot_bytes: int
    companies: int
    employees: int
    vacations: int
    certificates: int
    text_chars: int
    pdf_rows: int
    future_seconds: int


class ReportLimitError(ValueError):
    """Exportação recusada antes de produzir um PDF parcial."""


def _integer(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name, str(default))
    try:
        value = int(raw)
    except ValueError as error:
        raise ValueError(f"Configuração inválida: {name}") from error
    if not minimum <= value <= maximum:
        raise ValueError(f"Configuração fora do intervalo: {name}")
    return value


def data_limits() -> DataLimits:
    """Lê limites por operação; os máximos impedem desativação acidental."""
    return DataLimits(
        snapshot_bytes=_integer(
            "IBD_MAX_SNAPSHOT_BYTES", 16 * 1024 * 1024, 1024, 128 * 1024 * 1024
        ),
        companies=_integer("IBD_MAX_COMPANIES", 1000, 1, 10000),
        employees=_integer("IBD_MAX_EMPLOYEES", 5000, 1, 100000),
        vacations=_integer("IBD_MAX_VACATIONS", 20000, 1, 200000),
        certificates=_integer("IBD_MAX_CERTIFICATES", 5000, 1, 100000),
        text_chars=_integer("IBD_MAX_TEXT_CHARS", 512, 32, 4096),
        pdf_rows=_integer("IBD_MAX_PDF_ROWS", 2000, 1, 10000),
        future_seconds=_integer("IBD_MAX_FUTURE_SECONDS", 300, 0, 3600),
    )
