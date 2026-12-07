"""Validação da carga imutável para o futuro transporte nativo."""
import json
from uuid import uuid4

import pytest
from integracao_bd_dominio import sftp_payload, sync
from test_snapshot_v3_contract import v3


def test_validated_bytes_are_immutable_and_v3_requires_explicit_optin():
    value = v3.__wrapped__()
    content = json.dumps(value).encode('utf-8')
    name = value['snapshot_id'] + '.snapshot.json'
    manifest = json.dumps(sync._manifest(content, value, name)).encode('ascii')
    with pytest.raises(ValueError):
        sftp_payload.validate_payload(content, manifest, value['snapshot_id'])
    result = sftp_payload.validate_payload(content, manifest, value['snapshot_id'], allow_v3=True)
    assert result.snapshot == content and result.manifest == manifest
    assert result.snapshot_id == value['snapshot_id']


@pytest.mark.parametrize('mutation', ['content', 'manifest', 'identity'])
def test_rejects_corruption_and_inconsistent_identity(mutation):
    value = v3.__wrapped__()
    content = json.dumps(value).encode('utf-8')
    name = value['snapshot_id'] + '.snapshot.json'
    manifest = json.dumps(sync._manifest(content, value, name)).encode('ascii')
    if mutation == 'content': content += b' '
    if mutation == 'manifest': manifest += b'bad'
    identifier = str(uuid4()) if mutation == 'identity' else value['snapshot_id']
    with pytest.raises(ValueError):
        sftp_payload.validate_payload(content, manifest, identifier, allow_v3=True)
