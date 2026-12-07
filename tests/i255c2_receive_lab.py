import json
from datetime import UTC,datetime
from pathlib import Path
from uuid import uuid4
from integracao_bd_dominio import https_client,sftp_payload

def send_payload(value):
    payload=sftp_payload.from_private_snapshot(value,allow_v3=True)
    return https_client.send(payload,url='https://i255-proxy:8443/ingest',sender_id='synthetic',key_id='key',secret=b'x'*32,allow_v3=True,cafile='/tls/cert.pem')

def main():
    folder=next(Path('/custody').glob('attempt-*'))
    snap=next(folder.glob('*.snapshot.json'))
    first=json.loads(snap.read_bytes())
    prior=send_payload(first)
    newer=dict(first); newer['snapshot_id']=str(uuid4()); newer['generated_at']=datetime.now(UTC).isoformat()
    result=send_payload(newer)
    print('PRIOR='+prior+' NEW='+result+' NEW_UUID='+newer['snapshot_id'])
    assert prior=='duplicate' and result=='published'
if __name__=='__main__': main()
