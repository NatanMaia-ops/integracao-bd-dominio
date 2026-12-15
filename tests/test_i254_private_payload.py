import json

import pytest

from integracao_bd_dominio import sftp_payload
from test_snapshot_v3_contract import v3


def test_private_snapshot_is_serialized_once_and_validated():
    value = v3.__wrapped__()
    payload = sftp_payload.from_private_snapshot(value, allow_v3=True)
    value['companies'].clear()
    assert json.loads(payload.snapshot)['companies']
    assert sftp_payload.validate_payload(payload.snapshot, payload.manifest, payload.snapshot_id, allow_v3=True) == payload


def test_private_snapshot_v3_requires_opt_in():
    with pytest.raises(ValueError):
        sftp_payload.from_private_snapshot(v3.__wrapped__())
