"""Run a single approved Compose task under the cooperative capture lock."""
import argparse
from pathlib import Path
import shutil
import subprocess
from i255c_lock import exclusive_lock


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--project', required=True)
    parser.add_argument('--compose', required=True)
    parser.add_argument('--env-file', required=True)
    parser.add_argument('service', choices=('importer', 'ingestion-maintenance', 'identity-backup', 'maintenance'))
    parser.add_argument('args', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    docker = shutil.which('docker') or r'C:\Users\natan\AppData\Local\Programs\DockerDesktop\resources\bin\docker.exe'
    root = Path(__file__).resolve().parent.parent
    lock = root / 'artifacts' / '.i255c-capture.lock'
    lock.parent.mkdir(exist_ok=True)
    with exclusive_lock(lock):
        profile = 'importer' if args.service == 'importer' else 'maintenance'
        subprocess.run([docker, 'compose', '-p', args.project, '--env-file', args.env_file,
                        '-f', args.compose, '--profile', profile, 'run', '--rm', '--pull', 'never',
                        args.service, *args.args], check=True)


if __name__ == '__main__':
    try:
        main()
    except (OSError, subprocess.SubprocessError):
        raise SystemExit('Managed task failed or lock unavailable') from None
