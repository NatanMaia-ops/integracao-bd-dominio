"""Proveniência declarada e recência: contratos imutáveis e resolução sem I/O."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from enum import Enum
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class SourceKind(Enum):
    BUILTIN_DEMO = "builtin_demo"
    SQLITE = "sqlite"
    CUSTOM = "custom"


class Provenance(Enum):
    SYNTHETIC_DECLARED = "synthetic_declared"
    UNCONFIRMED = "unconfirmed"


class Freshness(Enum):
    NO_DATA = "no_data"
    CURRENT = "current"
    STALE = "stale"
    INCONSISTENT = "inconsistent"
    NOT_APPLICABLE = "not_applicable"
    UNCONFIRMED = "unconfirmed"
    FAILED = "failed"
    FAILED_STALE = "failed_stale"


def _aware(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Metadado temporal inválido")
    return value


def _iso(value):
    try:
        if type(value) is not str or not 1 <= len(value) <= 64:
            raise ValueError
        return _aware(datetime.fromisoformat(value))
    except (ValueError, TypeError):
        raise ValueError("Metadado temporal inválido") from None


def _validate_identity(snapshot_id, version, generated_at):
    try:
        if type(snapshot_id) is not str or not 1 <= len(snapshot_id) <= 64:
            raise ValueError
        UUID(snapshot_id)
        if type(version) is not int or version < 1:
            raise ValueError
        _aware(generated_at)
    except (ValueError, TypeError):
        raise ValueError("Identidade de conjunto inválida") from None


@dataclass(frozen=True)
class SnapshotMetadata:
    snapshot_id: str
    version: int
    generated_at: datetime
    imported_at: datetime | None
    local_import_failure_at: datetime | None = None

    def __post_init__(self):
        _validate_identity(self.snapshot_id, self.version, self.generated_at)
        if self.imported_at is not None:
            _aware(self.imported_at)
        if self.local_import_failure_at is not None:
            _aware(self.local_import_failure_at)

    @classmethod
    def from_snapshot(cls, snapshot):
        try:
            return cls(
                snapshot["snapshot_id"], snapshot["version"],
                _iso(snapshot["generated_at"]),
                _iso(snapshot["imported_at"]) if snapshot.get("imported_at") is not None else None,
                _iso(snapshot["local_import_failure_at"]) if snapshot.get("local_import_failure_at") is not None else None,
            )
        except (ValueError, TypeError, KeyError):
            raise ValueError("Metadados do snapshot inválidos") from None


@dataclass(frozen=True)
class SyntheticDeclaration:
    snapshot_id: str
    version: int
    generated_at: datetime

    def __post_init__(self):
        _validate_identity(self.snapshot_id, self.version, self.generated_at)


def parse_declaration(mode=None, snapshot_id=None, version=None, generated_at=None):
    """Valida valores fornecidos pelo chamador; nunca lê configuração ambiente."""
    values = (mode, snapshot_id, version, generated_at)
    if all(value is None for value in values):
        return None
    try:
        if mode != "synthetic" or any(type(value) is not str or not value for value in values):
            raise ValueError
        if len(version) > 64 or not version.isascii() or not version.isdecimal():
            raise ValueError
        parsed_version = int(version)
        if str(parsed_version) != version:
            raise ValueError
        return SyntheticDeclaration(snapshot_id, parsed_version, _iso(generated_at))
    except (ValueError, TypeError):
        raise ValueError("Declaração administrativa de proveniência inválida") from None


@dataclass(frozen=True)
class ReportMetadata:
    source: SourceKind
    provenance: Provenance
    freshness: Freshness
    snapshot: SnapshotMetadata | None
    evaluated_at: datetime
    generation_stale: bool = False

    def __post_init__(self):
        if not isinstance(self.source, SourceKind) or not isinstance(self.provenance, Provenance) or not isinstance(self.freshness, Freshness):
            raise ValueError("Estado de metadados inválido")
        if self.snapshot is not None and not isinstance(self.snapshot, SnapshotMetadata):
            raise ValueError("Metadados de conjunto inválidos")
        _aware(self.evaluated_at)


def resolve_metadata(source, snapshot, declaration, *, now, future_seconds=300, max_age_hours=48):
    """Recência da importação local; geração antiga é indicada separadamente."""
    if not isinstance(source, SourceKind):
        raise ValueError("Fonte de metadados inválida")
    if snapshot is not None and not isinstance(snapshot, SnapshotMetadata):
        raise ValueError("Metadados de conjunto inválidos")
    if declaration is not None and not isinstance(declaration, SyntheticDeclaration):
        raise ValueError("Declaração de proveniência inválida")
    _aware(now)
    if type(future_seconds) is not int or not 0 <= future_seconds <= 3600:
        raise ValueError("Tolerância temporal inválida")
    if type(max_age_hours) is not int or not 1 <= max_age_hours <= 720:
        raise ValueError("Janela de atualização inválida")
    provenance = Provenance.UNCONFIRMED
    if source is SourceKind.BUILTIN_DEMO:
        if snapshot is not None or declaration is not None:
            raise ValueError("Configuração de demonstração contraditória")
        return ReportMetadata(source, Provenance.SYNTHETIC_DECLARED, Freshness.NOT_APPLICABLE, None, now)
    if snapshot is None:
        freshness = Freshness.NO_DATA if source is SourceKind.SQLITE else Freshness.UNCONFIRMED
    else:
        if declaration is not None and (
            UUID(snapshot.snapshot_id), snapshot.version, snapshot.generated_at.astimezone(UTC)
        ) == (
            UUID(declaration.snapshot_id), declaration.version, declaration.generated_at.astimezone(UTC)
        ):
            provenance = Provenance.SYNTHETIC_DECLARED
        tolerance = timedelta(seconds=future_seconds)
        if snapshot.generated_at > now + tolerance or (
            snapshot.imported_at is not None and (
                snapshot.imported_at > now + tolerance
                or snapshot.imported_at < snapshot.generated_at - tolerance
            )
        ):
            freshness = Freshness.INCONSISTENT
        elif snapshot.local_import_failure_at is not None and snapshot.local_import_failure_at > now + tolerance:
            freshness = Freshness.INCONSISTENT
        elif snapshot.local_import_failure_at is not None and (snapshot.imported_at is None or snapshot.local_import_failure_at >= snapshot.imported_at):
            freshness = (Freshness.FAILED_STALE if snapshot.imported_at is not None
                         and now - snapshot.imported_at > timedelta(hours=max_age_hours)
                         else Freshness.FAILED)
        elif snapshot.imported_at is None:
            freshness = Freshness.UNCONFIRMED
        elif now - snapshot.imported_at > timedelta(hours=max_age_hours):
            freshness = Freshness.STALE
        else:
            freshness = Freshness.CURRENT
    generation_stale = bool(snapshot is not None and now - snapshot.generated_at > timedelta(hours=max_age_hours))
    return ReportMetadata(source, provenance, freshness, snapshot, now, generation_stale)


def source_text(source):
    return {
        SourceKind.BUILTIN_DEMO: "Demonstração incorporada",
        SourceKind.SQLITE: "SQLite persistente",
        SourceKind.CUSTOM: "Fonte personalizada ou não identificada",
    }[source]


def provenance_text(metadata):
    if metadata.source is SourceKind.BUILTIN_DEMO:
        return "DEMONSTRAÇÃO - DADOS FICTÍCIOS. Nenhuma consulta ao Domínio nesta fonte."
    if metadata.provenance is Provenance.SYNTHETIC_DECLARED:
        return "Dados declarados sintéticos — uso demonstrativo. Declaração administrativa; origem não autenticada por este painel."
    return "Origem dos dados: o painel ainda não registra a procedência individual de cada conjunto recebido."


def sync_text(metadata):
    if metadata.source is SourceKind.BUILTIN_DEMO:
        return "Nenhuma consulta ao Domínio nesta fonte."
    return "A sincronização com o Domínio ainda não passou por homologação formal."


def aso_readiness_text(metadata):
    if metadata.snapshot is not None and metadata.snapshot.version == 1:
        return "Este conjunto (versão 1) não distingue férias de situação desconhecida; o relatório de ASOs pode estar incompleto."
    return "A classificação funcional e a cobertura de ASOs ainda dependem de homologação da origem; confronte com os relatórios oficiais do Domínio em caso de dúvida."


def freshness_text(freshness):
    return {
        Freshness.NO_DATA: "Nenhum snapshot disponível",
        Freshness.CURRENT: "Importação local dentro da janela de recência",
        Freshness.STALE: "Importação local atrasada; dados potencialmente desatualizados",
        Freshness.INCONSISTENT: "Divergência de relógio ou metadados temporais inconsistentes",
        Freshness.NOT_APPLICABLE: "Recência não aplicável à demonstração incorporada",
        Freshness.UNCONFIRMED: "Recência não confirmada",
        Freshness.FAILED: "Falha local de importação; mantendo os últimos dados disponíveis",
        Freshness.FAILED_STALE: "Falha local de importação e importação local atrasada; mantendo os últimos dados disponíveis",
    }[freshness]


def timestamp_text(value):
    return value.isoformat() if value is not None else "Não disponível no conjunto atual"


def _brasilia_zone():
    """America/Sao_Paulo; sem base de fusos (Windows sem tzdata, imagem enxuta), usa UTC-03:00.

    O Brasil não adota horário de verão desde 2019, logo o deslocamento fixo é exato
    para os horários atuais; os instantes internos permanecem em UTC.
    """
    try:
        return ZoneInfo("America/Sao_Paulo")
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return timezone(timedelta(hours=-3), "BRT")


def format_brasilia(value, *, label=True):
    """DD/MM/AAAA HH:mm:ss no horário de Brasília; sem valor, o texto padrão de indisponibilidade."""
    if value is None:
        return timestamp_text(None)
    if value.tzinfo is None:
        value = value.astimezone()
    text = value.astimezone(_brasilia_zone()).strftime("%d/%m/%Y %H:%M:%S")
    return f"{text} (horário de Brasília)" if label else text


def freshness_indicator(freshness):
    """(estado visual, rótulo curto) do indicador do cabeçalho; só 'ok' e 'neutral' dispensam alerta."""
    return {
        Freshness.CURRENT: ("ok", "Dados atualizados"),
        Freshness.NOT_APPLICABLE: ("neutral", "Demonstração"),
        Freshness.STALE: ("warn", "Dados desatualizados"),
        Freshness.FAILED: ("warn", "Falha na atualização"),
        Freshness.FAILED_STALE: ("warn", "Dados desatualizados"),
        Freshness.INCONSISTENT: ("alert", "Datas inconsistentes"),
        Freshness.NO_DATA: ("alert", "Sem dados"),
        Freshness.UNCONFIRMED: ("warn", "Atualização não confirmada"),
    }[freshness]


def freshness_alert(metadata, imported_text):
    """Alerta destacado somente para atraso, falha, inconsistência ou indisponibilidade."""
    freshness = metadata.freshness
    if freshness is Freshness.STALE:
        return f"Os dados não são atualizados desde {imported_text}. As informações podem estar desatualizadas."
    if freshness is Freshness.FAILED:
        return "A última tentativa de atualização falhou. Estão sendo exibidos os últimos dados disponíveis."
    if freshness is Freshness.FAILED_STALE:
        return (f"A última tentativa de atualização falhou e a importação mais recente é de {imported_text}. "
                "Os dados exibidos podem estar desatualizados.")
    if freshness is Freshness.INCONSISTENT:
        return "As datas da sincronização estão inconsistentes (possível divergência de relógio). Verifique a atualização antes de usar os dados."
    if freshness is Freshness.NO_DATA:
        return "Nenhum conjunto de dados foi importado ainda. Os relatórios ficam disponíveis após a primeira sincronização."
    if freshness is Freshness.UNCONFIRMED:
        return "Não foi possível confirmar a data da última atualização dos dados."
    return None
