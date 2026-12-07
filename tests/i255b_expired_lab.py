import hashlib,hmac,http.client,ssl,time
from pathlib import Path
from integracao_bd_dominio.https_client import canonical_request

def main():
    folder=next(Path('/custody').glob('attempt-*'))
    snapshot=next(folder.glob('*.snapshot.json'))
    content=snapshot.read_bytes(); manifest=Path(str(snapshot)+'.manifest.json').read_bytes()
    identifier=snapshot.name.removesuffix('.snapshot.json')
    sh=hashlib.sha256(content).hexdigest(); mh=hashlib.sha256(manifest).hexdigest()
    ts=str(int(time.time())-1000); nonce='d'*64
    signature=hmac.new(b'x'*32, canonical_request('POST','/ingest','synthetic','key',identifier,sh,mh,ts,nonce),'sha256').hexdigest()
    headers={'Content-Type':'application/vnd.ibd.snapshot-pair','X-IBD-Sender':'synthetic','X-IBD-Key':'key','X-IBD-Snapshot':identifier,'X-IBD-Snapshot-SHA256':sh,'X-IBD-Manifest-SHA256':mh,'X-IBD-Timestamp':ts,'X-IBD-Nonce':nonce,'X-IBD-Signature':signature}
    conn=http.client.HTTPSConnection('i255-proxy',8443,context=ssl.create_default_context(cafile='/tls/cert.pem'),timeout=5)
    conn.request('POST','/ingest',len(manifest).to_bytes(4,'big')+manifest+content,headers)
    response=conn.getresponse(); response.read(); assert response.status==401, response.status
    print('AUTHENTICATED_EXPIRED_REJECTED=PASS')
    conn.close()
if __name__=='__main__': main()
