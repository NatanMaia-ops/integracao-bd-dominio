"""Checagens estáticas dos artefatos candidatos, sem Docker ou rede."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / 'deploy' / 'i25'


def test_services_separate_volumes_and_keep_proxy_unpublished():
    config = json.loads((DEPLOY / 'compose.json').read_text(encoding='utf-8'))
    web, importer = config['services']['web'], config['services']['importer']
    assert 'ports' not in web and importer['network_mode'] == 'none'
    assert web['read_only'] and importer['read_only']
    assert web['environment']['IBD_WEB_ENV'] == 'production'
    assert web['environment']['IBD_ALLOW_SNAPSHOT_V3'].endswith(':-no}')
    assert importer['environment']['IBD_ALLOW_SNAPSHOT_V3'] == web['environment']['IBD_ALLOW_SNAPSHOT_V3']
    assert next(v for v in web['volumes'] if v['target'] == '/panel')['read_only'] is True
    assert '/receiver' not in {v['target'] for v in web['volumes']}
    assert all(v.get('external') for v in config['volumes'].values())


def test_build_uses_explicit_current_source_and_offline_hashed_wheels():
    dockerfile = (DEPLOY / 'Dockerfile').read_text(encoding='utf-8')
    requirements = (DEPLOY / 'requirements.txt').read_text(encoding='utf-8')
    assert 'COPY --from=app / /opt/app/' in dockerfile
    assert '--network=none' in dockerfile and '--no-index' in dockerfile and '--require-hashes' in dockerfile
    assert 'fastapi==' in requirements and 'reportlab==' in requirements and '--hash=sha256:' in requirements
    assert 'sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e' in dockerfile


def test_identity_backup_uses_separate_volume_and_readonly_source():
    config = json.loads((DEPLOY / 'compose.json').read_text(encoding='utf-8'))
    service = config['services']['identity-backup']
    mounts = {v['target']: v for v in service['volumes']}
    assert mounts['/identity']['read_only'] is True
    assert mounts['/identity-backups']['source'] == 'identity-backups'
    assert config['volumes']['identity-backups']['external'] is True
    assert service['network_mode'] == 'none' and service['user'] == '10001:10001'


def test_https_receiver_has_minimal_mounts_and_private_credentials():
    config = json.loads((DEPLOY / 'compose.json').read_text(encoding='utf-8'))
    receiver = config['services']['https-receiver']
    mounts = {v['target']: v for v in receiver['volumes']}
    assert receiver['user'] == '10003:10003' and receiver['read_only']
    assert set(mounts) == {'/inbox', '/ingestion', '/receipts', '/run/secrets'}
    assert mounts['/receipts']['read_only'] and mounts['/run/secrets']['read_only']
    assert 'ports' not in receiver and '/panel' not in mounts and '/identity' not in mounts
    importer = config['services']['importer']
    assert importer['network_mode'] == 'none'
    assert any(v['target'] == '/receipts' and not v.get('read_only', False) for v in importer['volumes'])


def test_linux_receiver_lock_excludes_only_odbc_and_includes_font():
    original = (DEPLOY / 'requirements.txt').read_text(encoding='utf-8')
    target = (DEPLOY / 'requirements-linux.txt').read_text(encoding='utf-8')
    import re
    assert target == re.sub(r'^pyodbc==[^\n]* \\\n(?:    --hash=[^\n]*\n)+    # via integracao-bd-dominio\n', '', original, flags=re.MULTILINE)
    dockerfile = (DEPLOY / 'Dockerfile').read_text(encoding='utf-8')
    assert 'requirements-linux.txt' in dockerfile and 'DejaVuSans.ttf' in dockerfile and 'LICENSE.txt' in dockerfile
