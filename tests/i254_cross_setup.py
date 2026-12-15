"""Provisionamento sintético do laboratório HTTPS entre Windows e Linux."""
import os
import subprocess
import sys
from pathlib import Path

base = Path('/work')
for name in ('inbox', 'control', 'panel', 'ingestion', 'tls'):
    p = base / name
    p.mkdir()
    os.chown(p, 10003 if name in ('ingestion', 'tls') else 10002,
             10003 if name in ('inbox', 'ingestion', 'tls') else 10002)
    os.chmod(p, 0o3770 if name == 'inbox' else 0o700)
os.chmod(base, 0o755)
subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                '-keyout', '/work/tls/key.pem', '-out', '/work/tls/cert.pem', '-subj', '/CN=localhost',
                '-addext', 'subjectAltName=DNS:localhost'], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for name in ('cert.pem', 'key.pem'):
    os.chown(base / 'tls' / name, 10003, 10003)
    os.chmod(base / 'tls' / name, 0o644 if name == 'cert.pem' else 0o600)
os.chmod(base / 'tls', 0o755)
(base / 'receiver_app.py').write_text('''
from integracao_bd_dominio.https_receiver import _create_app
from integracao_bd_dominio.ingestion_delivery_lab import LabDelivery
from integracao_bd_dominio.ingestion_state import IngestionState
def create_app():
    state = IngestionState('/work/ingestion/state.sqlite3')
    return _create_app(credentials={('synthetic','key'): (b'x' * 32, {1,2})}, allow_v3=True,
                       delivery=LabDelivery(state, '/work/inbox', allow_v3=True))
''', encoding='utf-8')
os.chmod(base / 'receiver_app.py', 0o644)
env = dict(os.environ, PYTHONPATH='/labcode/src', PYTHONDONTWRITEBYTECODE='1')
def run(uid, gid, groups, code):
    def drop():
        os.setgroups(groups); os.setgid(gid); os.setuid(uid)
    subprocess.run([sys.executable, '-c', code], cwd='/labcode/src', env=env, preexec_fn=drop, check=True)
run(10003,10003,[], "from integracao_bd_dominio.ingestion_state import IngestionState; s=IngestionState.initialize('/work/ingestion/state.sqlite3'); s.migrate_publication()")
run(10002,10002,[10001,10003], "from integracao_bd_dominio.incidents import initialize_history; initialize_history('/work/control')")
