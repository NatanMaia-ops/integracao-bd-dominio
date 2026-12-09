"""Núcleo em memória da extração isolada por dupla leitura independente.

Garantia: estabilidade observada por dupla leitura (sem set_attr SNAPSHOT e sem
SET TEMPORARY OPTION). Supervisão e custódia ficam no supervisor Windows.
"""

import json
import time
from datetime import date

from integracao_bd_dominio.config import executable_extraction_scope
from integracao_bd_dominio.consistent import (
    DEFAULT_PASS_INTERVAL_SECONDS,
    DoubleReadInconclusiveError,
    observe_connection_state,
    run_double_read_passes,
    validate_pass_interval,
)
from integracao_bd_dominio.extractor import extract_snapshot
from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio.snapshots import validate_snapshot


def extract_after_guard(
    verifier,
    connect,
    *,
    companies,
    server,
    database,
    file_identity,
    uid,
    pwd,
    reference_date,
    snapshot_version=1,
    fonte_aso=None,
    pass_interval_seconds=DEFAULT_PASS_INTERVAL_SECONDS,
    sleep_fn=time.sleep,
    return_metadata=False,
    isolate_company_failures=False,
):
    """Executa duas passadas independentes via run_shmem e retorna a segunda passada validada.

    Cada passada abre e encerra sua própria conexão ODBC (sem alterar isolamento
    nem opções da sessão), observa passivamente autocommit e isolamento via SELECT,
    valida o conteúdo e calcula SHA-256 determinístico. Sem retry automático.
    Esta função não autoriza conexão, não publica e não grava dados.
    """
    scope = executable_extraction_scope(companies)
    if type(reference_date) is not date:
        raise ValueError("Data de referência inválida")
    if (
        type(snapshot_version) is not int
        or snapshot_version not in (1, 3)
        or (snapshot_version == 3 and fonte_aso not in ("atestados_ocupacionais", "monitoramento_saude"))
        or (snapshot_version == 1 and fonte_aso is not None)
    ):
        raise ValueError("Versão ou fonte inválida")
    interval = validate_pass_interval(pass_interval_seconds)

    first_connection_ref = []
    shmem_failure_type = getattr(verifier, "ShmemFailure", None)

    def _pass_connect(pass_number):
        def _checked_connect(*args, **kwargs):
            connection = connect(*args, **kwargs)
            if pass_number == 1:
                first_connection_ref.append(connection)
            elif first_connection_ref and connection is first_connection_ref[0]:
                try:
                    connection.close()
                except Exception:
                    pass
                if isinstance(shmem_failure_type, type):
                    raise shmem_failure_type("conexao_reutilizada")
                raise DoubleReadInconclusiveError(
                    "conexao_reutilizada",
                    "A segunda passada reutilizou a mesma conexão da primeira passada.",
                )
            else:
                first_connection_ref.clear()
            return connection

        return _checked_connect

    def _run_pass(pass_number):
        def _collect(connection):
            observation = observe_connection_state(connection)
            snap = extract_snapshot(
                connection,
                approved_companies=scope,
                snapshot_version=snapshot_version,
                reference_date=reference_date,
                **({"isolate_company_failures": True} if isolate_company_failures else {}),
                **({"fonte_aso": fonte_aso} if snapshot_version == 3 else {}),
            )
            validate_snapshot(snap, allow_v3=snapshot_version == 3)
            extracted_ids = {row["codi_emp"] for row in snap["companies"]}
            if (
                snap["version"] != snapshot_version
                or (snapshot_version == 3 and snap["fonte_aso"] != fonte_aso)
                or (not extracted_ids if isolate_company_failures else extracted_ids != set(scope))
                or not extracted_ids <= set(scope)
            ):
                raise ValueError("Snapshot incompatível com escopo autorizado")
            return snap, observation

        try:
            return verifier.run_shmem(
                _pass_connect(pass_number),
                server=server,
                database=database,
                file_identity=file_identity,
                uid=uid,
                pwd=pwd,
                _collector=_collect,
            )
        except Exception as error:
            if isinstance(shmem_failure_type, type) and type(error) is shmem_failure_type:
                raise DoubleReadInconclusiveError(
                    error.code,
                    f"Falha na passada {pass_number}: {error.code}",
                    cleanup=error.cleanup,
                ) from None
            raise

    try:
        result = run_double_read_passes(
            _run_pass,
            pass_interval_seconds=interval,
            sleep_fn=sleep_fn,
            allow_v3=snapshot_version == 3,
            return_metadata=return_metadata,
            per_company=isolate_company_failures,
        )
    except DoubleReadInconclusiveError as error:
        if isinstance(shmem_failure_type, type):
            raise shmem_failure_type(error.code, error.cleanup) from None
        raise

    snapshot = result.snapshot if return_metadata else result
    validate_snapshot(snapshot, allow_v3=snapshot_version == 3)
    extracted_ids = {row["codi_emp"] for row in snapshot["companies"]}
    if (
        snapshot["version"] != snapshot_version
        or (snapshot_version == 3 and snapshot["fonte_aso"] != fonte_aso)
        or (not extracted_ids if isolate_company_failures else extracted_ids != set(scope))
        or not extracted_ids <= set(scope)
    ):
        raise ValueError("Snapshot incompatível com escopo autorizado")
    return result


def encode_snapshot(snapshot, *, snapshot_version=1):
    """Valida bytes em memória; não autoriza gravação nem publica o conteúdo."""
    if type(snapshot_version) is not int or snapshot_version not in (1, 3):
        raise ValueError("Versão de snapshot incompatível")
    validate_snapshot(snapshot, allow_v3=snapshot_version == 3)
    if snapshot["version"] != snapshot_version:
        raise ValueError("Versão de snapshot incompatível")
    payload = json.dumps(snapshot, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > data_limits().snapshot_bytes:
        raise ValueError("Tamanho de snapshot excedido")
    restored = json.loads(payload)
    validate_snapshot(restored, allow_v3=snapshot_version == 3)
    if restored != snapshot:
        raise ValueError("Snapshot não preservado")
    return payload
