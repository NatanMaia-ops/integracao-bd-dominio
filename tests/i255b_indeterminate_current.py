import http.client,json,socket,ssl,threading,time,multiprocessing
from datetime import datetime, UTC
from pathlib import Path
from uuid import uuid4
from integracao_bd_dominio import https_client,sftp_payload

def main():
    folder=next(Path('/custody').glob('attempt-*'))
    value=json.loads(next(folder.glob('*.snapshot.json')).read_bytes())
    value['snapshot_id']=str(uuid4()); value['generated_at']=datetime.now(UTC).isoformat()
    payload=sftp_payload.from_private_snapshot(value,allow_v3=True)
    ready=threading.Event(); published=threading.Event(); results=[]
    def relay():
        ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain('/tls/cert.pem','/tls/key.pem')
        with socket.socket() as listener:
            listener.bind(('0.0.0.0',8444)); listener.listen(1); ready.set()
            raw,_=listener.accept()
            with raw,ctx.wrap_socket(raw,server_side=True) as conn:
                data=b''
                while b'\r\n\r\n' not in data: data+=conn.recv(65536)
                head,body=data.split(b'\r\n\r\n',1); lines=head.decode('ascii').split('\r\n')
                headers=dict(line.split(': ',1) for line in lines[1:]); length=int(headers['Content-Length'])
                while len(body)<length: body+=conn.recv(65536)
                upstream=http.client.HTTPConnection('https-receiver',8001,timeout=10)
                upstream.request('POST','/ingest',body,headers); response=upstream.getresponse(); response.read()
                results.append(response.status); upstream.close(); published.set()
                time.sleep(3)
    thread=threading.Thread(target=relay,daemon=True); thread.start(); assert ready.wait(3)
    before={p.pid for p in multiprocessing.active_children()}
    try:
        https_client.send(payload,url='https://i255-proxy:8444/ingest',sender_id='synthetic',key_id='key',secret=b'x'*32,allow_v3=True,cafile='/tls/cert.pem',global_timeout=1)
        raise AssertionError('confirmation incorrectly accepted')
    except https_client.DeliveryError: pass
    assert published.wait(5) and results==[201],results
    assert {p.pid for p in multiprocessing.active_children()}<=before
    def tunnel():
        import select
        with socket.socket() as listener:
            listener.bind(('127.0.0.1',8443)); listener.listen(1); tunnel_ready.set()
            client,_=listener.accept()
            with client, socket.create_connection(('192.168.16.10',8443),timeout=10) as upstream:
                while True:
                    readable,_,_=select.select([client,upstream],[],[],10)
                    if not readable: break
                    for endpoint in readable:
                        data=endpoint.recv(65536)
                        if not data: return
                        (upstream if endpoint is client else client).sendall(data)
    tunnel_ready=threading.Event(); threading.Thread(target=tunnel,daemon=True).start(); assert tunnel_ready.wait(3)
    result=https_client.send(payload,url='https://i255-proxy:8443/ingest',sender_id='synthetic',key_id='key',secret=b'x'*32,allow_v3=True,cafile='/tls/cert.pem')
    assert result=='duplicate',result
    print('INDETERMINATE_PUBLISHED_THEN_DUPLICATE=PASS snapshot='+payload.snapshot_id)
if __name__=='__main__': main()
