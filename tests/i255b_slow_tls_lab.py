import multiprocessing
import socket
import ssl
import threading
import time
from pathlib import Path
from integracao_bd_dominio import https_client, sftp_payload

def main():
    folder = next(Path('/custody').glob('attempt-*'))
    snapshot = next(folder.glob('*.snapshot.json'))
    payload = sftp_payload.validate_payload(snapshot.read_bytes(), Path(str(snapshot) + '.manifest.json').read_bytes(), snapshot.name.removesuffix('.snapshot.json'), allow_v3=True)
    listener = socket.socket()
    listener.bind(('127.0.0.1', 8444))
    listener.listen(1)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain('/tls/cert.pem', '/tls/key.pem')
    def server():
        with listener.accept()[0] as raw:
            with ctx.wrap_socket(raw, server_side=True) as conn:
                conn.recv(4096)
                time.sleep(5)
    threading.Thread(target=server, daemon=True).start()
    before = {p.pid for p in multiprocessing.active_children()}
    start = time.monotonic()
    try:
        https_client.send(payload, url='https://i255-proxy:8444/ingest', sender_id='synthetic', key_id='key', secret=b'x'*32, allow_v3=True, cafile='/tls/cert.pem', global_timeout=1)
        raise AssertionError('unexpected confirmation')
    except https_client.DeliveryError:
        pass
    elapsed = time.monotonic() - start
    assert elapsed >= 0.9 and elapsed < 5
    assert {p.pid for p in multiprocessing.active_children()} <= before
    print(f'TLS_BLOCKED_TIMEOUT_NO_CHILD=PASS elapsed={elapsed:.3f}s')

if __name__ == '__main__':
    main()
