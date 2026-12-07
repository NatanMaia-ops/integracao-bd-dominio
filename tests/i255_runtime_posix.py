"""Inicialização sintética do receptor sem rede em container descartável."""
import json
import os
import subprocess
import sys
from pathlib import Path

base = Path('/tmp/ibd-i255')
base.mkdir()
os.chmod(base, 0o755)
for name in ('inbox', 'receipts', 'state'):
    path = base / name
    path.mkdir()
    os.chown(path, 10003 if name == 'state' else 10002, 10003)
    os.chmod(path, 0o3770 if name == 'inbox' else 0o2750 if name == 'receipts' else 0o700)
credential = base / 'machine.json'
credential.write_text(json.dumps({'sender': 'synthetic', 'key_id': 'key', 'secret_hex': '78' * 32, 'companies': [1, 2]}))
os.chown(credential, 10003, 10003)
os.chmod(credential, 0o600)
env = dict(os.environ, IBD_HTTPS_RECEIVER_ENABLED='yes', IBD_HTTPS_CREDENTIAL_FILE=str(credential),
           IBD_HTTPS_INGESTION_SQLITE=str(base / 'state' / 'state.sqlite3'), IBD_HTTPS_INBOX=str(base / 'inbox'),
           IBD_HTTPS_RECEIPTS_DIR=str(base / 'receipts'), IBD_HTTPS_IMPORTER_UID='10002', IBD_ALLOW_SNAPSHOT_V3='yes')
def run(code):
    def drop():
        os.setgroups([]); os.setgid(10003); os.setuid(10003)
    subprocess.run([sys.executable, '-c', code], env=env, preexec_fn=drop, check=True)
run("from integracao_bd_dominio.ingestion_state import IngestionState; s=IngestionState.initialize('/tmp/ibd-i255/state/state.sqlite3'); s.migrate_publication()")
run("from integracao_bd_dominio.https_runtime import create_app; assert create_app(); print('EXPLICIT_RUNTIME_STARTUP=PASS')")
os.chmod(credential, 0o644)
run("from integracao_bd_dominio.https_runtime import create_app; exec(\"try:\\n create_app()\\n raise AssertionError('permissão insegura aceita')\\nexcept ValueError: pass\"); print('INSECURE_SECRET_REJECTED=PASS')")
os.chmod(credential, 0o600)
run("import os; from integracao_bd_dominio.https_runtime import create_app; os.environ.pop('IBD_HTTPS_CREDENTIAL_FILE'); exec(\"try:\\n create_app()\\n raise AssertionError('configuracao ausente aceita')\\nexcept ValueError: pass\"); print('MISSING_CONFIG_REJECTED=PASS')")
run("import os; from integracao_bd_dominio.https_runtime import create_app; os.environ['IBD_ALLOW_SNAPSHOT_V3']='true'; exec(\"try:\\n create_app()\\n raise AssertionError('opcao invalida aceita')\\nexcept ValueError: pass\"); print('INVALID_V3_CONFIG_REJECTED=PASS')")
run("import sqlite3; from integracao_bd_dominio.https_runtime import create_app; db=sqlite3.connect('/tmp/ibd-i255/state/state.sqlite3'); db.execute('PRAGMA application_id=0'); db.close(); exec(\"try:\\n create_app()\\n raise AssertionError('estado incompatível aceito')\\nexcept ValueError: pass\"); print('INVALID_STATE_REJECTED=PASS')")
