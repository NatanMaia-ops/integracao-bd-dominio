"""Transações para conexão SQLite já protegida; não abre arquivos nem garante custódia."""
import hashlib
import json

from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio.snapshots import validate_snapshot


def _decode(payload, *, allow_v3=False):
    if type(payload) is not bytes or len(payload) > data_limits().snapshot_bytes:
        raise ValueError('Payload inválido')
    data = json.loads(payload)
    validate_snapshot(data, allow_v3=allow_v3)
    if data['version'] != 1 and not (allow_v3 is True and data['version'] == 3):
        raise ValueError('Versão inválida')
    return data


def configure(connection):
    if connection.in_transaction:
        raise ValueError('Transação já iniciada')
    mode = connection.execute('PRAGMA journal_mode=PERSIST').fetchone()[0]
    if mode.lower() != 'persist':
        raise ValueError('Journal indisponível')
    connection.execute('PRAGMA synchronous=FULL')
    if connection.execute('PRAGMA synchronous').fetchone()[0] != 2:
        raise ValueError('Synchronous indisponível')
    connection.execute('CREATE TABLE IF NOT EXISTS snapshots (id TEXT PRIMARY KEY, size INTEGER NOT NULL, sha256 TEXT NOT NULL, payload BLOB NOT NULL)')


def insert_snapshot(connection, payload, *, allow_v3=False):
    data = _decode(payload, allow_v3=allow_v3)
    if connection.in_transaction:
        raise ValueError('Transação já iniciada')
    connection.execute('BEGIN IMMEDIATE')
    try:
        connection.execute('INSERT INTO snapshots VALUES (?, ?, ?, ?)',
                           (data['snapshot_id'], len(payload), hashlib.sha256(payload).hexdigest(), payload))
        connection.execute('COMMIT')
    except BaseException:
        if connection.in_transaction:
            connection.execute('ROLLBACK')
        raise
    return data['snapshot_id']


def read_snapshot(connection, identifier, *, allow_v3=False):
    row = connection.execute('SELECT size, sha256, payload FROM snapshots WHERE id = ?', (identifier,)).fetchone()
    if row is None:
        return None
    size, digest, payload = row
    if type(payload) is not bytes or type(size) is not int or size != len(payload) or digest != hashlib.sha256(payload).hexdigest():
        raise ValueError('Integridade inválida')
    data = _decode(payload, allow_v3=allow_v3)
    if data['snapshot_id'] != identifier:
        raise ValueError('Identificador divergente')
    return data
