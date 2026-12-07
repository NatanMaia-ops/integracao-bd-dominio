"""Núcleo em memória da extração v1; supervisão e custódia ficam no comando H04.4."""
import json
from datetime import date

from integracao_bd_dominio.config import executable_extraction_scope
from integracao_bd_dominio.consistent import extract_consistently
from integracao_bd_dominio.extractor import extract_snapshot
from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio.snapshots import validate_snapshot


def extract_after_guard(verifier, connect, *, companies, server, database, file_identity, uid, pwd, reference_date, snapshot_version=1, fonte_aso=None):
    """Retorna snapshot em memória somente após identidade, rollback e close.

    A data explícita ativa o classificador existente; estados sem evidência permanecem desconhecidos.
    Esta função não autoriza conexão, não publica e não grava dados.
    """
    scope = executable_extraction_scope(companies)
    if type(reference_date) is not date:
        raise ValueError("Data de referência inválida")
    if type(snapshot_version) is not int or snapshot_version not in (1, 3) or (snapshot_version == 3 and fonte_aso not in ('atestados_ocupacionais', 'monitoramento_saude')) or (snapshot_version == 1 and fonte_aso is not None):
        raise ValueError("Versão ou fonte inválida")

    def collect(connection):
        return extract_consistently(
            connection,
            extract=lambda current: extract_snapshot(
                current, approved_companies=scope, snapshot_version=snapshot_version, reference_date=reference_date,
                **({'fonte_aso': fonte_aso} if snapshot_version == 3 else {}),
            ),
        )

    snapshot = verifier.run_shmem(
        connect, server=server, database=database, file_identity=file_identity,
        uid=uid, pwd=pwd, _collector=collect,
    )
    validate_snapshot(snapshot, allow_v3=snapshot_version == 3)
    if snapshot["version"] != snapshot_version or (snapshot_version == 3 and snapshot['fonte_aso'] != fonte_aso) or {row["codi_emp"] for row in snapshot["companies"]} != set(scope):
        raise ValueError("Snapshot incompatível com escopo autorizado")
    return snapshot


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
