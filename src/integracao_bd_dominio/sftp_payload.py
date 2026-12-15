"""Validação em memória para futuros adaptadores de transporte."""
from dataclasses import dataclass
import json

from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio.snapshots import validate_snapshot
from integracao_bd_dominio.sync import _manifest, _verify_manifest


@dataclass(frozen=True)
class ValidatedPayload:
    snapshot_id: str
    snapshot: bytes
    manifest: bytes


def validate_payload(content, manifest, snapshot_id, *, allow_v3=False):
    if type(content) is not bytes or type(manifest) is not bytes or type(snapshot_id) is not str:
        raise ValueError('Carga inválida')
    if len(content) > data_limits().snapshot_bytes or len(manifest) > 2048:
        raise ValueError('Carga excede limite')
    data = validate_snapshot(json.loads(content), allow_v3=allow_v3 is True)
    if data['snapshot_id'] != snapshot_id:
        raise ValueError('Identidade divergente')
    _verify_manifest(manifest, content, data, snapshot_id + '.snapshot.json')
    return ValidatedPayload(snapshot_id, content, manifest)


def from_private_snapshot(snapshot, *, allow_v3=False):
    """Constrói um par imutável a partir do snapshot já lido da custódia."""
    validate_snapshot(snapshot, allow_v3=allow_v3 is True)
    content = json.dumps(snapshot, ensure_ascii=False, allow_nan=False,
                         separators=(',', ':')).encode('utf-8')
    # A identidade e o manifesto são derivados dos mesmos bytes que serão enviados.
    captured = json.loads(content)
    identifier = captured['snapshot_id']
    manifest = (json.dumps(_manifest(content, captured, identifier + '.snapshot.json'),
                           ensure_ascii=True, separators=(',', ':')) + '\n').encode('ascii')
    return validate_payload(content, manifest, identifier, allow_v3=allow_v3)
