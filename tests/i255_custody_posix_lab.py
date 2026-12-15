"""Ensaio sintético em container descartável, iniciado pelo operador local."""
import os
import subprocess
import sys
from pathlib import Path

root = Path('/work')
receiver = root / 'receiver'
inbox, control, panel, custody = receiver / 'inbox', receiver / 'control', root / 'panel', root / 'custody'
for directory in (receiver, inbox, control, panel, custody):
    directory.mkdir(exist_ok=True)
for directory in (inbox, control, panel, custody, receiver):
    os.chown(directory, 10002, 10003 if directory == inbox else 10002)
    os.chmod(directory, 0o3770 if directory == inbox else 0o700)
os.chmod(receiver, 0o755)

env = dict(os.environ, PYTHONPATH='/labcode/src', IBD_RECEIVER_STATE_DIR=str(control), IBD_RECEIVER_CUSTODY_DIR=str(custody),
           IBD_INBOX_SENDER_UID='10003', IBD_INBOX_SHARED_GID='10003',
           IBD_SQLITE_READ_GID='10001', IBD_ALLOW_SNAPSHOT_V3='yes', PYTHONDONTWRITEBYTECODE='1')


def run(uid, gid, groups, code):
    def drop():
        os.setgroups(groups)
        os.setgid(gid)
        os.setuid(uid)
    subprocess.run([sys.executable, '-c', code], env=env, preexec_fn=drop, cwd='/labcode/src', check=True)


run(10002, 10002, [10001, 10003], '''
from integracao_bd_dominio.incidents import initialize_history
initialize_history('/work/receiver/control')
''')
run(10003, 10003, [], '''
import json, os
from datetime import UTC, datetime
from uuid import UUID
from integracao_bd_dominio import atomic_inbox, sftp_payload
value = {'snapshot_id': '12345678-1234-4234-8234-123456789abc', 'version': 3,
         'generated_at': datetime.now(UTC).isoformat(), 'companies': [{'codi_emp': 1, 'nome_emp': 'Empresa fictícia'}],
         'employees': [], 'vacations': [], 'certificates': [], 'fonte_aso': 'monitoramento_saude'}
payload = sftp_payload.from_private_snapshot(value, allow_v3=True)
real_write = atomic_inbox._write
def fail(path, content):
    if path.name.endswith('.manifest.json'): raise OSError('interrupcao')
    real_write(path, content)
atomic_inbox._write = fail
try:
    atomic_inbox.publish('/work/receiver/inbox', payload, allow_v3=True)
    raise AssertionError('interrupcao nao detectada')
except OSError: pass
assert not list(__import__('pathlib').Path('/work/receiver/inbox').glob('attempt-*'))
atomic_inbox._write = real_write
atomic_inbox.uuid4 = lambda: UUID('00000000-0000-4000-8000-000000000001')
path = atomic_inbox.publish('/work/receiver/inbox', payload, allow_v3=True)
assert path.stat().st_uid == os.getuid() and path.stat().st_mode & 0o777 == 0o750
assert all(x.stat().st_mode & 0o777 == 0o640 for x in path.iterdir())
try:
    atomic_inbox.publish('/work/receiver/inbox', payload, allow_v3=True)
    raise AssertionError('colisao nao recusada')
except FileExistsError: pass
assert (path / 'ready').read_bytes() == payload.manifest
print('PUBLICATION_INTERRUPTION_COLLISION_PERMISSIONS=PASS')
''')
run(10002, 10002, [10001, 10003], '''
from integracao_bd_dominio.sync import import_inbox
from integracao_bd_dominio.snapshots import load_snapshot
assert import_inbox('/work/receiver/inbox', '/work/panel/panel.sqlite3') == 1
result = load_snapshot('/work/panel/panel.sqlite3', allow_v3=True)
assert result['snapshot_id'] == '12345678-1234-4234-8234-123456789abc'
assert result['companies'][0]['nome_emp'] == 'Empresa fictícia'
from pathlib import Path
assert list(Path('/work/custody').glob('attempt-*/validated.json'))
assert not Path('/work/receiver/control/custody').exists()
print('IMPORT_SQLITE_NON_ROOT=PASS')
''')
os.chmod(inbox, 0o777)
run(10003, 10003, [], '''
from datetime import UTC, datetime
from uuid import uuid4
from integracao_bd_dominio import atomic_inbox, sftp_payload
value = {'snapshot_id': str(uuid4()), 'version': 3, 'generated_at': datetime.now(UTC).isoformat(),
         'companies': [], 'employees': [], 'vacations': [], 'certificates': [], 'fonte_aso': 'monitoramento_saude'}
try:
    atomic_inbox.publish('/work/receiver/inbox', sftp_payload.from_private_snapshot(value, allow_v3=True), allow_v3=True)
    raise AssertionError('permissoes inseguras aceitas')
except ValueError: pass
print('UNSAFE_PERMISSIONS_REJECTED=PASS')
''')
