import importlib.util
import json
from pathlib import Path
import pytest

spec = importlib.util.spec_from_file_location('preflight', Path('scripts/i262_preflight.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_manifest_detects_tamper_and_unsafe_paths(tmp_path):
    import hashlib
    (tmp_path / 'item').write_bytes(b'valid')
    manifest = {'version': 1, 'files': {'item': {'size': 5, 'sha256': hashlib.sha256(b'valid').hexdigest()}}}
    module.verify_files(tmp_path, manifest)
    (tmp_path / 'item').write_bytes(b'wrong')
    with pytest.raises(ValueError): module.verify_files(tmp_path, manifest)
    manifest['files'] = {'../outside': {'size': 0, 'sha256': '0' * 64}}
    with pytest.raises(ValueError): module.verify_files(tmp_path, manifest)


def test_manual_review_requires_complete_matching_evidence(tmp_path):
    import hashlib
    manifest = tmp_path / 'manifest.json'
    manifest.write_bytes(b'manifest')
    review = {'project': 'lab', 'phase': 'after', 'manifest_sha256': hashlib.sha256(b'manifest').hexdigest(), 'reviewer': 'synthetic', 'reviewed_at': '2026-12-05', 'checks': {k: 'PASS' for k in ('manifest_authenticity', 'permissions', 'secrets', 'volume_capacity', 'sqlite_compatibility', 'proxy')}}
    assert module.manual_review_status(review, manifest, 'lab', 'after') == 'PASS'
    review['checks']['proxy'] = 'PENDENTE'
    assert module.manual_review_status(review, manifest, 'lab', 'after') == 'PENDENTE'
    review['checks']['proxy'] = 'FAIL'
    assert module.manual_review_status(review, manifest, 'lab', 'after') == 'FAIL'
    review['project'] = 'other'
    with pytest.raises(ValueError): module.manual_review_status(review, manifest, 'lab', 'after')
