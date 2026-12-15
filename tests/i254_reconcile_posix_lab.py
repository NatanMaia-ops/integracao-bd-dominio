"""Ensaio por fases em volume sintético persistente; sem rede."""
import os
import subprocess
import sys
from pathlib import Path

base = Path('/work')
env = dict(os.environ, PYTHONPATH='/labcode/src', PYTHONDONTWRITEBYTECODE='1',
           IBD_RECEIVER_STATE_DIR='/work/control', IBD_INBOX_SENDER_UID='10003',
           IBD_INBOX_SHARED_GID='10003', IBD_SQLITE_READ_GID='10001', IBD_ALLOW_SNAPSHOT_V3='yes')

def run(uid, gid, groups, code):
    def drop():
        os.setgroups(groups); os.setgid(gid); os.setuid(uid)
    subprocess.run([sys.executable, '-c', code], cwd='/labcode/src', env=env, preexec_fn=drop, check=True)

payload = '''
from integracao_bd_dominio import sftp_payload
value = {'snapshot_id':'12345678-1234-4234-8234-123456789abc','version':3,
 'generated_at':'2026-01-01T00:00:00+00:00','companies':[{'codi_emp':1,'nome_emp':'Ficticia'}],
 'employees':[],'vacations':[],'certificates':[],'fonte_aso':'monitoramento_saude'}
item = sftp_payload.from_private_snapshot(value, allow_v3=True)
'''
phase = sys.argv[1]
if phase == 'init':
    for name in ('inbox', 'control', 'panel', 'ingestion'):
        (base / name).mkdir()
        os.chown(base / name, 10003 if name == 'ingestion' else 10002, 10003 if name in ('inbox', 'ingestion') else 10002)
        os.chmod(base / name, 0o3770 if name == 'inbox' else 0o700)
    os.chmod(base, 0o755)
    run(10002,10002,[10001,10003], "from integracao_bd_dominio.incidents import initialize_history; initialize_history('/work/control')")
    run(10003,10003,[], "from integracao_bd_dominio.ingestion_state import IngestionState; s=IngestionState.initialize('/work/ingestion/state.sqlite3'); s.migrate_publication()")
elif phase == 'publish':
    run(10003,10003,[], payload + '''
from integracao_bd_dominio.ingestion_state import IngestionState
from integracao_bd_dominio.ingestion_delivery_lab import LabDelivery
s=IngestionState('/work/ingestion/state.sqlite3')
def fail(*args): raise OSError('synthetic crash before confirmation')
s.confirm_publication=fail
try: LabDelivery(s,'/work/inbox',allow_v3=True)._deliver(item,'sender','a'*64)
except OSError: pass
else: raise AssertionError('failure not triggered')
assert not IngestionState('/work/ingestion/state.sqlite3').is_published(item.snapshot_id)
print('PUBLISHED_UNCONFIRMED=PASS')
''')
elif phase == 'import':
    run(10002,10002,[10001,10003], '''
from integracao_bd_dominio.sync import import_inbox
from integracao_bd_dominio.snapshots import load_snapshot
assert import_inbox('/work/inbox','/work/panel/panel.sqlite3') == 1
assert load_snapshot('/work/panel/panel.sqlite3',allow_v3=True)['snapshot_id'] == '12345678-1234-4234-8234-123456789abc'
print('IMPORT_BEFORE_CONFIRMATION=PASS')
''')
elif phase == 'reconcile':
    run(10003,10003,[], payload + '''
from pathlib import Path
from integracao_bd_dominio.ingestion_state import IngestionState
from integracao_bd_dominio.ingestion_delivery_lab import LabDelivery
s=IngestionState('/work/ingestion/state.sqlite3')
assert LabDelivery(s,'/work/inbox',allow_v3=True)._deliver(item,'sender','b'*64) == 'duplicate'
assert s.is_published(item.snapshot_id)
assert len(list(Path('/work/inbox').glob('attempt-*'))) == 1
print('RECONCILED_WITHOUT_REPUBLICATION=PASS')
''')
    run(10002,10002,[10001,10003], '''
from integracao_bd_dominio.snapshots import load_snapshot
assert load_snapshot('/work/panel/panel.sqlite3',allow_v3=True)['snapshot_id'] == '12345678-1234-4234-8234-123456789abc'
print('LAST_VALID_PRESERVED=PASS')
''')
else:
    raise ValueError('fase inválida')
