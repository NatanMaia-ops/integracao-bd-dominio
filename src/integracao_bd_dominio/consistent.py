"""Extração por dupla leitura independente com comparação determinística SHA-256.

Garantia oferecida: estabilidade observada por dupla leitura.
Esta estratégia NÃO comprova consistência transacional (SNAPSHOT/MVCC) no banco
de origem, não altera o nível de isolamento nem opções da sessão ODBC e utiliza
exclusivamente consultas SELECT no fluxo operacional.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import time
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from typing import Any, NoReturn

from integracao_bd_dominio.extractor import extract_snapshot
from integracao_bd_dominio.snapshots import validate_snapshot

DEFAULT_PASS_INTERVAL_SECONDS = 1.0
MAX_PASS_INTERVAL_SECONDS = 60.0
GUARANTEE_LABEL = "estabilidade_observada_dupla_leitura"
VOLATILE_SNAPSHOT_FIELDS = frozenset({"snapshot_id", "generated_at"})


class DoubleReadInconclusiveError(RuntimeError):
    """Erro sanitizado indicando resultado INCONCLUSIVO (exit code 2), sem publicação."""

    def __init__(self, code: str, message: str, *, cleanup: tuple[str, ...] = ()):
        super().__init__(message)
        self.code = code
        self.cleanup = tuple(cleanup)


@dataclass(frozen=True)
class ConnectionObservation:
    """Observação passiva da sessão ODBC, sem modificar atributos ou opções."""

    autocommit: bool
    isolation_level: str


@dataclass(frozen=True)
class DoubleReadResult:
    """Resultado validado da segunda passada com metadados de auditoria interna."""

    snapshot: dict
    business_sha256: str
    pass1_isolation: str
    pass2_isolation: str
    pass1_autocommit: bool
    pass2_autocommit: bool
    pass_interval_seconds: float
    guarantee: str = GUARANTEE_LABEL
    # Empresas da segunda passada excluídas por divergência/ausência (modo por empresa).
    excluded_companies: tuple[int, ...] = ()


def _raise_inconclusive(
    code: str,
    message: str,
    *,
    cleanup: tuple[str, ...] = (),
) -> NoReturn:
    try:
        raise DoubleReadInconclusiveError(code, message, cleanup=cleanup) from None
    except DoubleReadInconclusiveError as error:
        error.__context__ = None
        raise


def validate_pass_interval(seconds: int | float) -> float:
    """Valida intervalo configurável entre passadas (0 a 60 segundos)."""
    if (
        type(seconds) not in (int, float)
        or not math.isfinite(seconds)
        or not 0.0 <= float(seconds) <= MAX_PASS_INTERVAL_SECONDS
    ):
        raise ValueError("Intervalo entre passadas inválido")
    return float(seconds)


def observe_autocommit(connection: Any) -> bool:
    """Verifica explicitamente o comportamento de autocommit sem alterá-lo."""
    try:
        value = connection.autocommit
    except Exception:  # noqa: BLE001 - erro ODBC pode conter credenciais
        _raise_inconclusive(
            "autocommit_indeterminado",
            "Comportamento de autocommit da conexão ODBC indisponível.",
        )
    if type(value) is not bool:
        _raise_inconclusive(
            "autocommit_indeterminado",
            "Comportamento de autocommit da conexão ODBC não é booleano.",
        )
    return value


def observe_isolation_level(connection: Any) -> str:
    """Observa passivamente o isolamento efetivo por SELECT, sem modificá-lo."""
    cursor = None
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT CONNECTION_PROPERTY('isolation_level')")
        row = cursor.fetchone()
        value = row[0] if row else None
    except Exception:  # noqa: BLE001 - erro ODBC pode conter credenciais
        _raise_inconclusive(
            "isolamento_observado_indisponivel",
            "Falha ao observar passivamente o nível de isolamento da sessão ODBC.",
        )
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:  # noqa: BLE001 - erro ODBC pode conter credenciais
                _raise_inconclusive(
                    "limpeza_falhou",
                    "Falha ao fechar cursor na observação passiva de isolamento.",
                    cleanup=("fechamento_cursor_falhou",),
                )
    if isinstance(value, str):
        normalized = value.strip().lower()
        return normalized if normalized else "indeterminado"
    if type(value) is int:
        return str(value)
    return "indeterminado"


def observe_connection_state(connection: Any) -> ConnectionObservation:
    """Observa passivamente autocommit e isolamento efetivo da conexão ODBC."""
    autocommit = observe_autocommit(connection)
    isolation_level = observe_isolation_level(connection)
    return ConnectionObservation(autocommit=autocommit, isolation_level=isolation_level)


def _entity_sort_key(table: str, version: int) -> Callable[[dict], tuple]:
    if table == "companies":
        return lambda row: (row["codi_emp"],)
    if table == "employees":
        return lambda row: (row["codi_emp"], row["i_empregados"])
    if table == "vacations":
        return lambda row: (row["codi_emp"], row["i_empregados"], row["i_ferias_aquisitivos"])
    if table == "certificates":
        if version == 3:
            return lambda row: (
                row["codi_emp"],
                row["i_empregados"],
                row["fonte_aso"],
                row["id_aso_origem"],
            )
        return lambda row: (
            row["codi_emp"],
            row["i_empregados"],
            row["i_atestado_ocupacional"],
        )
    raise ValueError(f"Entidade desconhecida: {table}")


def canonical_business_payload(
    snapshot: dict,
    *,
    allow_v3: bool | None = None,
) -> dict:
    """Valida e normaliza integralmente o conteúdo de negócio do snapshot.

    Exclui somente metadados voláteis (snapshot_id e generated_at).
    Valida contrato, duplicidades, limites e integridade referencial via
    validate_snapshot e ordena todas as entidades por chaves completas.
    """
    if type(snapshot) is not dict:
        raise ValueError("Estrutura do snapshot inválida")
    use_v3 = (snapshot.get("version") == 3) if allow_v3 is None else allow_v3
    validate_snapshot(snapshot, allow_v3=use_v3)
    version = snapshot["version"]
    payload: dict[str, Any] = {}
    for key, value in snapshot.items():
        if key in VOLATILE_SNAPSHOT_FIELDS:
            continue
        if key in ("companies", "employees", "vacations", "certificates"):
            payload[key] = sorted(value, key=_entity_sort_key(key, version))
        else:
            payload[key] = value
    return payload


def canonical_business_sha256(
    snapshot: dict,
    *,
    allow_v3: bool | None = None,
) -> str:
    """Calcula SHA-256 determinístico sobre o conteúdo de negócio canônico."""
    payload = canonical_business_payload(snapshot, allow_v3=allow_v3)
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def company_business_hashes(snapshot: dict, *, allow_v3: bool | None = None) -> dict[int, str]:
    """SHA-256 canônico do conteúdo de negócio de cada empresa do snapshot."""
    payload = canonical_business_payload(snapshot, allow_v3=allow_v3)
    result = {}
    for company in payload["companies"]:
        code = company["codi_emp"]
        part = {
            key: [row for row in payload[key] if row["codi_emp"] == code]
            for key in ("companies", "employees", "vacations", "certificates")
        }
        if "fonte_aso" in payload:
            part["fonte_aso"] = payload["fonte_aso"]
        encoded = json.dumps(part, ensure_ascii=False, allow_nan=False, sort_keys=True,
                             separators=(",", ":")).encode("utf-8")
        result[code] = hashlib.sha256(encoded).hexdigest()
    return result


def restrict_snapshot_to_companies(snapshot: dict, keep) -> dict:
    """Cópia do snapshot restrita às empresas indicadas (mantém identificador e data)."""
    keep = frozenset(keep)
    return {
        key: ([row for row in value if row["codi_emp"] in keep]
              if key in ("companies", "employees", "vacations", "certificates") else value)
        for key, value in snapshot.items()
    }


def run_double_read_passes(
    pass_runner: Callable[[int], tuple[dict, ConnectionObservation]],
    *,
    pass_interval_seconds: int | float = DEFAULT_PASS_INTERVAL_SECONDS,
    sleep_fn: Callable[[float], None] = time.sleep,
    allow_v3: bool = False,
    return_metadata: bool = False,
    context_managed: bool = False,
    per_company: bool = False,
) -> dict | DoubleReadResult:
    """Executa duas passadas independentes, sem retry automático.

    Com per_company=True, a consistência é exigida empresa a empresa: somente as
    empresas presentes e idênticas nas duas passadas são publicadas; divergentes
    ou ausentes em uma das passadas são excluídas e a rodada só é inconclusiva se
    nenhuma empresa for consistente.

    Descarta o payload da primeira passada após calcular seu SHA-256 para
    limitar o pico de memória e publica exclusivamente o conteúdo validado da
    segunda passada quando os hashes determinísticos coincidem.
    """
    interval = validate_pass_interval(pass_interval_seconds)

    # Passada 1
    try:
        snapshot_1, obs_1 = pass_runner(1)
        hash_1 = canonical_business_sha256(snapshot_1, allow_v3=allow_v3)
        company_hashes_1 = company_business_hashes(snapshot_1, allow_v3=allow_v3) if per_company else None
    except DoubleReadInconclusiveError:
        raise
    except Exception:  # noqa: BLE001 - erro ODBC pode conter credenciais
        _raise_inconclusive(
            "passada_1_falhou",
            "Estabilidade observada por dupla leitura falhou na primeira passada.",
        )
    # Libera referência ao payload da primeira passada antes do intervalo e da segunda passada.
    del snapshot_1

    if interval > 0.0:
        sleep_fn(interval)

    # Passada 2 (sem retry automático)
    try:
        snapshot_2, obs_2 = pass_runner(2)
        hash_2 = canonical_business_sha256(snapshot_2, allow_v3=allow_v3)
        company_hashes_2 = company_business_hashes(snapshot_2, allow_v3=allow_v3) if per_company else None
    except DoubleReadInconclusiveError:
        raise
    except Exception:  # noqa: BLE001 - erro ODBC pode conter credenciais
        _raise_inconclusive(
            "passada_2_falhou",
            "Estabilidade observada por dupla leitura falhou na segunda passada.",
        )

    excluded: tuple[int, ...] = ()
    if per_company:
        consistent = {
            code for code, digest in company_hashes_2.items()
            if code in company_hashes_1 and hmac.compare_digest(company_hashes_1[code], digest)
        }
        if not consistent:
            _raise_inconclusive(
                "divergencia_dupla_leitura",
                "Nenhuma empresa consistente entre as duas passadas independentes; resultado INCONCLUSIVO.",
            )
        excluded = tuple(sorted(set(company_hashes_2) - consistent))
        snapshot_2 = restrict_snapshot_to_companies(snapshot_2, consistent)
        canonical_business_sha256(snapshot_2, allow_v3=allow_v3)
    elif not hmac.compare_digest(hash_1, hash_2):
        _raise_inconclusive(
            "divergencia_dupla_leitura",
            "Divergência de conteúdo detectada entre as duas passadas independentes; resultado INCONCLUSIVO.",
        )

    if return_metadata:
        return DoubleReadResult(
            snapshot=snapshot_2,
            business_sha256=hash_2,
            pass1_isolation=obs_1.isolation_level,
            pass2_isolation=obs_2.isolation_level,
            pass1_autocommit=obs_1.autocommit,
            pass2_autocommit=obs_2.autocommit,
            pass_interval_seconds=interval,
            excluded_companies=excluded,
        )
    return snapshot_2


def extract_double_read(
    connection_factory: Callable[[], Any],
    *,
    extract: Callable[[Any], dict] = extract_snapshot,
    pass_interval_seconds: int | float = DEFAULT_PASS_INTERVAL_SECONDS,
    sleep_fn: Callable[[float], None] = time.sleep,
    allow_v3: bool = False,
    return_metadata: bool = False,
    context_managed: bool = False,
) -> dict | DoubleReadResult:
    """Executa dupla extração independente com duas conexões ODBC distintas.

    Preserva as configurações padrão do driver ODBC, verifica autocommit
    explicitamente sem modificá-lo, observa passivamente o isolamento via SELECT,
    encerra adequadamente cada conexão (rollback somente quando autocommit=False,
    seguido de close) e compara o conteúdo de negócio via SHA-256 determinístico.
    """
    if not callable(connection_factory):
        _raise_inconclusive(
            "conexao_unica_nao_suportada",
            "Dupla leitura independente exige fábrica de conexões; conexão única não é permitida.",
        )

    first_connection_ref: list[Any] = []

    def _run_pass(pass_number: int) -> tuple[dict, ConnectionObservation]:
        pass_code = "passada_1_falhou" if pass_number == 1 else "passada_2_falhou"
        stack = ExitStack()
        try:
            resource = connection_factory()
            connection = stack.enter_context(resource) if context_managed else resource
        except DoubleReadInconclusiveError:
            stack.close()
            raise
        except Exception:  # noqa: BLE001 - erro ODBC pode conter credenciais
            stack.close()
            _raise_inconclusive(
                pass_code,
                f"Falha ao abrir conexão ODBC na passada {pass_number}.",
            )

        if pass_number == 1:
            first_connection_ref.append(connection)
        elif first_connection_ref and connection is first_connection_ref[0]:
            try:
                connection.close()
            except Exception:  # noqa: BLE001
                pass
            _raise_inconclusive(
                "conexao_reutilizada",
                "A segunda passada reutilizou o mesmo objeto de conexão da primeira passada.",
            )
        else:
            first_connection_ref.clear()

        autocommit: bool | None = None
        failure_code: str | None = None
        failure_message: str | None = None
        cleanup: list[str] = []
        result: dict | None = None
        observation: ConnectionObservation | None = None

        try:
            autocommit = observe_autocommit(connection)
            isolation_level = observe_isolation_level(connection)
            observation = ConnectionObservation(
                autocommit=autocommit,
                isolation_level=isolation_level,
            )
            result = extract(connection)
        except DoubleReadInconclusiveError as error:
            failure_code = error.code
            failure_message = str(error)
            cleanup.extend(error.cleanup)
        except Exception:  # noqa: BLE001 - erro ODBC pode conter credenciais
            failure_code = pass_code
            failure_message = f"Falha na leitura da passada {pass_number}."
        finally:
            if autocommit is False:
                try:
                    connection.rollback()
                except Exception:  # noqa: BLE001 - erro ODBC pode conter credenciais
                    cleanup.append("rollback_falhou")
            if not context_managed:
                try:
                    connection.close()
                except Exception:  # noqa: BLE001 - erro ODBC pode conter credenciais
                    cleanup.append("fechamento_conexao_falhou")
            else:
                try:
                    stack.close()
                except Exception:  # noqa: BLE001 - erro ODBC pode conter credenciais
                    cleanup.append("fechamento_conexao_falhou")

        if failure_code or cleanup:
            code = failure_code or "limpeza_falhou"
            message = failure_message or f"Falha ao encerrar conexão ODBC na passada {pass_number}."
            _raise_inconclusive(code, message, cleanup=tuple(dict.fromkeys(cleanup)))

        assert result is not None and observation is not None
        return result, observation

    return run_double_read_passes(
        _run_pass,
        pass_interval_seconds=pass_interval_seconds,
        sleep_fn=sleep_fn,
        allow_v3=allow_v3,
        return_metadata=return_metadata,
    )


def extract_consistently(
    connection: Any,
    *,
    extract: Callable[[Any], dict] = extract_snapshot,
) -> NoReturn:
    """Caminho legado bloqueado: set_attr SNAPSHOT foi removido sem fallback silencioso."""
    del connection, extract
    _raise_inconclusive(
        "estrategia_snapshot_removida",
        "Extração SNAPSHOT via set_attr foi removida; utilize extract_double_read "
        "(estabilidade observada por dupla leitura) sem fallback silencioso.",
    )
