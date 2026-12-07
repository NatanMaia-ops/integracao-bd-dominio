"""Laboratório sintético de HTTPS; executar apenas em container exclusivo."""
import os
import subprocess
import sys
from pathlib import Path

base = Path('/work')
for name in ('inbox', 'control', 'panel', 'ingestion', 'tls'):
    (base / name).mkdir()
    os.chown(base / name, 10003 if name in ('ingestion', 'tls') else 10002,
             10003 if name in ('inbox', 'ingestion', 'tls') else 10002)
    os.chmod(base / name, 0o3770 if name == 'inbox' else 0o700)
os.chmod(base, 0o755)
subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                '-keyout', '/work/tls/key.pem', '-out', '/work/tls/cert.pem', '-subj', '/CN=localhost',
                '-addext', 'subjectAltName=DNS:localhost'], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for name in ('key.pem', 'cert.pem'):
    os.chown(base / 'tls' / name, 10003, 10003)
    os.chmod(base / 'tls' / name, 0o600 if name == 'key.pem' else 0o644)
os.chmod(base / 'tls', 0o755)
app = base / 'receiver_app.py'
app.write_text('''
from integracao_bd_dominio.https_receiver import _create_app
from integracao_bd_dominio.ingestion_delivery_lab import LabDelivery
from integracao_bd_dominio.ingestion_state import IngestionState
def create_app():
    state = IngestionState('/work/ingestion/state.sqlite3')
    return _create_app(credentials={('synthetic','key'): (b'x' * 32, {1})}, allow_v3=True,
                       delivery=LabDelivery(state, '/work/inbox', allow_v3=True))
''', encoding='utf-8')
os.chmod(app, 0o644)
env = dict(os.environ, PYTHONPATH='/work:/labcode/src', PYTHONDONTWRITEBYTECODE='1',
           IBD_RECEIVER_STATE_DIR='/work/control', IBD_INBOX_SENDER_UID='10003',
           IBD_INBOX_SHARED_GID='10003', IBD_SQLITE_READ_GID='10001', IBD_ALLOW_SNAPSHOT_V3='yes')


def drop(uid, gid, groups):
    def action():
        os.setgroups(groups); os.setgid(gid); os.setuid(uid)
    return action


def run(uid, gid, groups, code):
    subprocess.run([sys.executable, '-c', code], env=env, cwd='/work',
                   preexec_fn=drop(uid, gid, groups), check=True)


run(10003, 10003, [], '''
from integracao_bd_dominio.ingestion_state import IngestionState
s = IngestionState.initialize('/work/ingestion/state.sqlite3'); s.migrate_publication()
''')
run(10002, 10002, [10001, 10003], '''
from integracao_bd_dominio.incidents import initialize_history
initialize_history('/work/control')
''')

def server():
    return subprocess.Popen([sys.executable, '-m', 'uvicorn', 'receiver_app:create_app', '--factory',
                             '--host', '127.0.0.1', '--port', '18443', '--ssl-keyfile', '/work/tls/key.pem',
                             '--ssl-certfile', '/work/tls/cert.pem', '--no-access-log'],
                            env=env, cwd='/work', preexec_fn=drop(10003, 10003, []))

def client(expected):
    run(10003, 10003, [], '''
import time
from datetime import UTC, datetime
from integracao_bd_dominio import https_client, sftp_payload
from integracao_bd_dominio.ingestion_state import IngestionState
value = {'snapshot_id':'12345678-1234-4234-8234-123456789abc', 'version':3,
         'generated_at':'2026-01-01T00:00:00+00:00', 'companies':[{'codi_emp':1,'nome_emp':'Empresa ficticia'}],
         'employees':[], 'vacations':[], 'certificates':[], 'fonte_aso':'monitoramento_saude'}
payload = sftp_payload.from_private_snapshot(value, allow_v3=True)
for _ in range(50):
    try:
        result = https_client.send(payload, url='https://localhost:18443/ingest', sender_id='synthetic', key_id='key',
                                   secret=b'x'*32, allow_v3=True, cafile='/work/tls/cert.pem', timeout=2)
        break
    except https_client.DeliveryError:
        time.sleep(.1)
else: raise AssertionError('servidor indisponivel')
assert result == %r, result
assert IngestionState('/work/ingestion/state.sqlite3').is_published(payload.snapshot_id)
print('HTTPS_' + result.upper() + '=PASS')
for url, ca in [('https://localhost:18443/ingest', None), ('https://127.0.0.1:18443/ingest', '/work/tls/cert.pem')]:
    try:
        https_client.send(payload, url=url, sender_id='synthetic', key_id='key', secret=b'x'*32, allow_v3=True, cafile=ca)
        raise AssertionError('TLS invalido aceito')
    except https_client.DeliveryError: pass
print('TLS_INVALID_CERT_AND_HOSTNAME=PASS')
''' % expected)

proc = server()
try:
    client('published')
finally:
    proc.terminate(); proc.wait(timeout=10)
proc = server()
try:
    client('duplicate')
finally:
    proc.terminate(); proc.wait(timeout=10)
run(10002, 10002, [10001, 10003], '''
from integracao_bd_dominio.sync import import_inbox
from integracao_bd_dominio.snapshots import load_snapshot
assert import_inbox('/work/inbox','/work/panel/panel.sqlite3') == 1
assert load_snapshot('/work/panel/panel.sqlite3', allow_v3=True)['snapshot_id'] == '12345678-1234-4234-8234-123456789abc'
print('HTTPS_INBOX_IMPORT_SQLITE=PASS')
''')
assert len(list((base / 'inbox').glob('attempt-*'))) == 1
print('RESTART_AND_SINGLE_PUBLICATION=PASS')
