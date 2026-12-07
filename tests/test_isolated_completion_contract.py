import hashlib
import importlib.util
import json
from pathlib import Path

import pytest
from test_f2_branch_projection import snapshot

path = Path(__file__).resolve().parents[1] / 'scripts' / 'isolated_completion_contract.py'
spec = importlib.util.spec_from_file_location('completion_contract', path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_contract_accepts_valid_and_rejects_modified_bytes():
    data = snapshot()
    payload = json.dumps(data).encode()
    record = {'version': 1, 'id': data['snapshot_id'], 'file': data['snapshot_id'] + '.ibd-data',
              'size': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}
    encoded = json.dumps(record).encode()
    assert module.validate_completion_bytes(encoded, payload) == data
    with pytest.raises(ValueError):
        module.validate_completion_bytes(encoded, payload + b' ')
    record['file'] = '../outside'
    with pytest.raises(ValueError):
        module.validate_completion_bytes(json.dumps(record).encode(), payload)
    with pytest.raises(ValueError):
        module.validate_completion_bytes(b'{"version":1,"version":1}', payload)
