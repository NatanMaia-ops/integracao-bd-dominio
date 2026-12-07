import importlib.util
from pathlib import Path
import pytest


spec = importlib.util.spec_from_file_location('i262_start', Path('scripts/i255c_start_restored.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_image_must_match_expected_identity_and_compose(monkeypatch):
    monkeypatch.setattr(module, 'inspect_image', lambda image: 'sha256:' + 'a' * 64)
    config = {'services': {'web': {'image': 'candidate'}, 'https-receiver': {'image': 'candidate'}}}
    module.verify_image('candidate', 'sha256:' + 'a' * 64, config)
    with pytest.raises(ValueError):
        module.verify_image('candidate', 'sha256:' + 'b' * 64, config)
    config['services']['web']['image'] = 'other'
    with pytest.raises(ValueError):
        module.verify_image('candidate', 'sha256:' + 'a' * 64, config)
