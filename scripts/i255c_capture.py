"""Offline Compose volume capture for an explicitly controlled environment."""
"""Captura fria de volumes Compose em ambiente controlado."""
import argparse
import json
try:
    from i255c_lock import exclusive_lock
except ModuleNotFoundError:
    from scripts.i255c_lock import exclusive_lock
from pathlib import Path
import subprocess
import sys
import shutil

COMPONENTS = ('panel', 'identity', 'ingestion', 'inbox', 'custody', 'receipts', 'receiver')
MAINTENANCE_BACKUP_OWNER = '10002:10002'
DOCKER = shutil.which('docker') or r'C:\Users\natan\AppData\Local\Programs\DockerDesktop\resources\bin\docker.exe'


def run(args, *, capture=False):
    return subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE if capture else None).stdout


def _resolve_backup_owner(config, backup_volume):
    """Authorize 10002:10002 only when capturing into the Compose maintenance backups volume."""
    backups_cfg = (config.get('volumes') or {}).get('backups') or {}
    if backups_cfg.get('name') != backup_volume:
        return None
    maintenance = (config.get('services') or {}).get('maintenance') or {}
    if maintenance.get('user') != MAINTENANCE_BACKUP_OWNER:
        raise ValueError('Unexpected maintenance owner for Compose backups volume')
    mounts = maintenance.get('volumes') or []
    if not any(
        item.get('type') == 'volume'
        and item.get('source') == 'backups'
        and item.get('target') == '/backups'
        and not item.get('read_only', False)
        for item in mounts
    ):
        raise ValueError('Compose maintenance service does not mount backups read-write')
    return MAINTENANCE_BACKUP_OWNER


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--project', required=True)
    p.add_argument('--compose', required=True)
    p.add_argument('--env-file', required=True)
    p.add_argument('--backup-volume', required=True)
    p.add_argument('--backup-id', required=True)
    p.add_argument('--image', required=True)
    a = p.parse_args()
    root = Path(__file__).resolve().parent.parent
    lock_path = root / 'artifacts' / '.i255c-capture.lock'
    lock_path.parent.mkdir(exist_ok=True)
    with exclusive_lock(lock_path):
        return _capture(p, root, a, None)


def _capture(p, root, a, lock):
    compose = [DOCKER, 'compose', '-p', a.project, '--profile', 'importer', '--profile', 'maintenance', '--env-file', a.env_file, '-f', a.compose]
    config = json.loads(run(compose + ['config', '--format', 'json'], capture=True))
    volumes = {name: config['volumes'][name]['name'] for name in COMPONENTS}
    if len(set(volumes.values())) != len(COMPONENTS) or a.backup_volume in volumes.values():
        raise ValueError('Volume identity conflict')
    allowed_owner = _resolve_backup_owner(config, a.backup_volume)
    run([DOCKER, 'volume', 'inspect', a.backup_volume], capture=True)
    active = [line for line in run(compose + ['ps', '--services', '--filter', 'status=running'], capture=True).splitlines() if line.strip()]
    print('PROJECT=' + a.project + ' ACTIVE=' + ','.join(active), flush=True)
    print('SOURCE_VOLUMES=' + json.dumps(volumes, sort_keys=True), flush=True)
    try:
        if active:
            run(compose + ['stop', '--timeout', '30', *active])
        _assert_no_writers(volumes, a.project, backup_volume=a.backup_volume)
        cmd = [DOCKER, 'run', '--rm', '--pull=never', '--network', 'none', '--read-only', '--user', '0:0',
               '--tmpfs', '/tmp:rw,nosuid,nodev,size=32m', '-e', 'PYTHONPATH=/app',
               '-e', 'PYTHONDONTWRITEBYTECODE=1']
        if allowed_owner is not None:
            cmd += ['-e', 'IBD_BACKUP_ALLOWED_OWNER=' + allowed_owner]
        cmd += ['-v', str(root / 'src') + ':/app:ro',
                '-v', str(root / 'scripts' / 'i255c_capture_helper.py') + ':/helper.py:ro',
                '-v', a.backup_volume + ':/backup']
        for name, volume in volumes.items():
            cmd += ['-v', volume + ':/source/' + name + ':ro']
        cmd += [a.image, 'python', '/helper.py', a.backup_id]
        _assert_no_writers(volumes, a.project, backup_volume=a.backup_volume)
        run(cmd)
        _assert_no_writers(volumes, a.project, backup_volume=a.backup_volume)
    finally:
        if active:
            run(compose + ['start', *active])
            print('RESUMED=' + ','.join(active), flush=True)


def _assert_no_writers(volumes, project, *, backup_volume=None):
    del project
    protected = set(volumes.values())
    if backup_volume is not None:
        protected.add(backup_volume)
    ids = [line for line in run([DOCKER, 'ps', '-q'], capture=True).splitlines() if line.strip()]
    for container in ids:
        info = json.loads(run([DOCKER, 'inspect', container], capture=True))[0]
        mounted = {item.get('Name') for item in info.get('Mounts', [])
                   if item.get('Type') == 'volume' and item.get('RW') is True}
        if mounted.intersection(protected):
            raise RuntimeError('Active writer remains on protected volume')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        print('Capture failed; consult private partial artifacts.', file=sys.stderr)
        raise SystemExit(1) from None
