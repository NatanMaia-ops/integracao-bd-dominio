"""Ensaios negativos sintéticos sobre volume exclusivo de laboratório."""
import os
import subprocess
import sys
from pathlib import Path

env = dict(os.environ, PYTHONPATH='/work:/labcode/src', PYTHONDONTWRITEBYTECODE='1')
def drop():
    os.setgroups([]); os.setgid(10003); os.setuid(10003)
def client(code):
    subprocess.run([sys.executable, '-c', code], cwd='/work', env=env, preexec_fn=drop, check=True)
proc = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'receiver_app:create_app', '--factory', '--host',
                         '127.0.0.1', '--port', '18443', '--ssl-keyfile', '/work/tls/key.pem',
                         '--ssl-certfile', '/work/tls/cert.pem', '--no-access-log'],
                        cwd='/work', env=env, preexec_fn=drop)
try:
    client('''
import time, ssl, http.client, hashlib, hmac
from integracao_bd_dominio import https_client, sftp_payload
value = {'snapshot_id':'12345678-1234-4234-8234-123456789abc', 'version':3,
         'generated_at':'2026-01-01T00:00:00+00:00', 'companies':[{'codi_emp':1,'nome_emp':'Empresa ficticia'}],
         'employees':[], 'vacations':[], 'certificates':[], 'fonte_aso':'monitoramento_saude'}
payload = sftp_payload.from_private_snapshot(value, allow_v3=True)
timestamp = str(int(time.time())); nonce = 'c'*64
sh = hashlib.sha256(payload.snapshot).hexdigest(); mh = hashlib.sha256(payload.manifest).hexdigest()
fields = ('POST','/ingest','synthetic','key',payload.snapshot_id,sh,mh,timestamp,nonce)
sig = hmac.new(b'x'*32, https_client.canonical_request(*fields), 'sha256').hexdigest()
headers = {'Content-Type':'application/vnd.ibd.snapshot-pair','X-IBD-Sender':'synthetic','X-IBD-Key':'key',
           'X-IBD-Snapshot':payload.snapshot_id,'X-IBD-Snapshot-SHA256':sh,'X-IBD-Manifest-SHA256':mh,
           'X-IBD-Timestamp':timestamp,'X-IBD-Nonce':nonce,'X-IBD-Signature':sig}
body = len(payload.manifest).to_bytes(4,'big') + payload.manifest + payload.snapshot
ctx = ssl.create_default_context(cafile='/work/tls/cert.pem')
for i in range(50):
    try:
        con = http.client.HTTPSConnection('localhost',18443,context=ctx,timeout=2); con.request('POST','/ingest',body,headers)
        response = con.getresponse(); response.read(); status = response.status; con.close(); break
    except ConnectionRefusedError: time.sleep(.1)
else: raise AssertionError('servidor indisponivel')
assert status == 200, status
con = http.client.HTTPSConnection('localhost',18443,context=ctx,timeout=2); con.request('POST','/ingest',body,headers)
response=con.getresponse(); response.read(); assert response.status != 200 and response.status != 201; con.close()
value['companies'][0]['nome_emp'] = 'Divergente ficticia'
try:
    https_client.send(sftp_payload.from_private_snapshot(value,allow_v3=True),url='https://localhost:18443/ingest',sender_id='synthetic',key_id='key',secret=b'x'*32,allow_v3=True,cafile='/work/tls/cert.pem')
    raise AssertionError('conflito aceito')
except https_client.DeliveryError: pass
print('REPLAY_AND_CONFLICT_REJECTED=PASS')
''')
    os.chmod('/work/inbox', 0o3750)
    try:
        client('''
from integracao_bd_dominio import https_client, sftp_payload
from integracao_bd_dominio.ingestion_state import IngestionState
value = {'snapshot_id':'12345678-1234-4234-8234-123456789abd','version':3,
 'generated_at':'2026-01-01T00:00:00+00:00','companies':[{'codi_emp':1,'nome_emp':'Ficticia'}],
 'employees':[],'vacations':[],'certificates':[],'fonte_aso':'monitoramento_saude'}
try:
    https_client.send(sftp_payload.from_private_snapshot(value,allow_v3=True),url='https://localhost:18443/ingest',sender_id='synthetic',key_id='key',secret=b'x'*32,allow_v3=True,cafile='/work/tls/cert.pem')
    raise AssertionError('falha confirmada como sucesso')
except https_client.DeliveryError: pass
assert not IngestionState('/work/ingestion/state.sqlite3').is_published(value['snapshot_id'])
print('PUBLICATION_FAILURE_UNCONFIRMED=PASS')
''')
    finally:
        os.chmod('/work/inbox', 0o3770)
finally:
    proc.terminate(); proc.wait(timeout=10)
assert len(list(Path('/work/inbox').glob('attempt-*'))) == 1
