"""Provisionamento exclusivamente sintético para o ensaio do receptor."""
import json
import os
import subprocess
import sys
from pathlib import Path

for path, uid, gid, mode in [('/inbox', 10002, 10003, 0o3770),
                             ('/ingestion', 10003, 10003, 0o700),
                             ('/receipts', 10002, 10003, 0o2750),
                             ('/machine', 10003, 10003, 0o700)]:
    os.chown(path, uid, gid); os.chmod(path, mode)
secret = Path('/machine/machine.json')
secret.write_text(json.dumps({'sender': 'synthetic', 'key_id': 'key', 'secret_hex': '78' * 32, 'companies': [1, 2]}))
os.chown(secret, 10003, 10003); os.chmod(secret, 0o600)
def drop():
    os.setgroups([]); os.setgid(10003); os.setuid(10003)
subprocess.run([sys.executable, '-c', "from integracao_bd_dominio.ingestion_state import IngestionState; s=IngestionState.initialize('/ingestion/state.sqlite3'); s.migrate_publication()"], preexec_fn=drop, check=True)
