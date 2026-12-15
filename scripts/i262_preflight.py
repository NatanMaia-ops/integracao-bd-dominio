"""Read-only preflight for a versioned operational package."""
import argparse
import hashlib
import json
import platform
import re
import shutil
import subprocess
from pathlib import Path, PurePosixPath


def verify_files(root, manifest):
    if manifest.get('version') != 1 or not isinstance(manifest.get('files'), dict) or not manifest['files']:
        raise ValueError('Invalid manifest')
    for name, record in manifest['files'].items():
        relative = PurePosixPath(name)
        if relative.is_absolute() or '..' in relative.parts or not relative.parts or '\\' in name:
            raise ValueError('Unsafe path')
        path = root.joinpath(*relative.parts)
        if any(p.is_symlink() for p in [path, *list(path.parents)[:len(relative.parts)-1]]) or not path.is_file():
            raise ValueError('Missing or unsafe file')
        h = hashlib.sha256()
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                h.update(block)
        if path.stat().st_size != record['size'] or h.hexdigest() != record['sha256']:
            raise ValueError('Integrity mismatch')


def docker(*args):
    result = subprocess.run(['docker', *args], check=True, capture_output=True, text=True)
    return result.stdout


def manual_review_status(review, manifest_path, project, phase):
    required = {'manifest_authenticity', 'permissions', 'secrets', 'volume_capacity', 'sqlite_compatibility', 'proxy'}
    digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    if (not isinstance(review, dict) or review.get('project') != project
            or review.get('phase') != phase or phase != 'after'
            or review.get('manifest_sha256') != digest
            or not isinstance(review.get('reviewer'), str) or not review['reviewer'].strip()
            or not isinstance(review.get('reviewed_at'), str) or not review['reviewed_at'].strip()):
        raise ValueError('Invalid manual review identity')
    checks = review.get('checks')
    if not isinstance(checks, dict) or set(checks) != required or any(v not in ('PASS', 'FAIL', 'PENDENTE') for v in checks.values()):
        raise ValueError('Invalid manual review checks')
    if 'FAIL' in checks.values():
        return 'FAIL'
    return 'PENDENTE' if 'PENDENTE' in checks.values() else 'PASS'


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--package', required=True)
    p.add_argument('--env-file', required=True)
    p.add_argument('--project', required=True)
    p.add_argument('--phase', choices=('before', 'after'), required=True)
    p.add_argument('--min-free-bytes', type=int, required=True)
    p.add_argument('--manual-review')
    a = p.parse_args()
    root = Path(a.package).resolve()
    manifest = json.loads((root / 'manifest.json').read_text(encoding='utf-8'))
    verify_files(root, manifest)
    if platform.system() != 'Linux' or platform.machine() not in ('x86_64', 'amd64'):
        raise ValueError('Linux amd64 required')
    if a.min_free_bytes <= 0 or shutil.disk_usage(root).free < a.min_free_bytes:
        raise ValueError('Insufficient disk space')
    docker('compose', 'version')
    image = manifest['image']['tag']
    found = docker('image', 'inspect', image, '--format', '{{.Id}}').strip()
    if found != manifest['image']['id'] or not re.fullmatch(r'sha256:[0-9a-f]{64}', found):
        raise ValueError('Image identity mismatch')
    compose = ['compose', '-p', a.project, '--env-file', a.env_file, '-f', str(root / 'deploy/i25/compose.json'), '--profile', 'importer', '--profile', 'maintenance']
    config = json.loads(docker(*compose, 'config', '--format', 'json'))
    for service in config['services'].values():
        if service.get('ports') or service.get('image') != image:
            raise ValueError('Unexpected exposure or image')
    names = [volume['name'] for volume in config['volumes'].values()]
    if len(names) != len(set(names)):
        raise ValueError('Duplicate volumes')
    if a.phase == 'after':
        for name in names:
            docker('volume', 'inspect', name)
        for network in config['networks'].values():
            docker('network', 'inspect', network['name'])
    print('INTEGRITY_PLATFORM_IMAGE_COMPOSE=PASS')
    print('VOLUMES_NETWORK=' + ('PASS' if a.phase == 'after' else 'NAO_APLICAVEL'))
    status = 'PENDENTE'
    if a.manual_review:
        review = json.loads(Path(a.manual_review).read_text(encoding='utf-8'))
        status = manual_review_status(review, root / 'manifest.json', a.project, a.phase)
    print('MANUAL_REVIEW=' + status)
    print('PREFLIGHT=' + status + ' phase=' + a.phase)
    return {'PASS': 0, 'FAIL': 1, 'PENDENTE': 2}[status]


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        raise SystemExit('PREFLIGHT=FAIL; configuration, integrity or infrastructure check failed') from None
