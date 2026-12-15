"""Validação em memória de proposta de registro; não estabelece custódia NTFS."""
import hashlib
import json
import re
import uuid

from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio.snapshots import validate_snapshot


def validate_completion_bytes(record_bytes, payload):
    """Valida correspondência dos bytes; não comprova conclusão ou origem."""
    if type(record_bytes) is not bytes or len(record_bytes) > 1024:
        raise ValueError("Registro inválido")
    if type(payload) is not bytes or len(payload) > data_limits().snapshot_bytes:
        raise ValueError("Dados inválidos")

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Campo duplicado")
            result[key] = value
        return result

    record = json.loads(record_bytes, object_pairs_hook=unique)
    if type(record) is not dict or set(record) != {"version", "id", "file", "size", "sha256"}:
        raise ValueError("Registro inválido")
    identifier = record["id"]
    if (type(identifier) is not str or str(uuid.UUID(identifier)) != identifier
            or type(record["version"]) is not int or record["version"] != 1
            or record["file"] != identifier + ".ibd-data"
            or type(record["size"]) is not int or record["size"] != len(payload)
            or type(record["sha256"]) is not str
            or not re.fullmatch(r"[0-9a-f]{64}", record["sha256"])
            or hashlib.sha256(payload).hexdigest() != record["sha256"]):
        raise ValueError("Registro divergente")
    snapshot = json.loads(payload, object_pairs_hook=unique)
    validate_snapshot(snapshot)
    if snapshot["version"] != 1 or snapshot["snapshot_id"] != identifier:
        raise ValueError("Snapshot divergente")
    return snapshot
