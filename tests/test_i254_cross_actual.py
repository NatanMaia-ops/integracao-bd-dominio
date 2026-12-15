"""Laboratório sintético autorizado: transporte HTTPS real pelo loopback local."""
import asyncio
import socket
import sys
import hashlib
import hmac
import http.client
import json
import ssl
import threading
import time
import pytest
from pathlib import Path
import uvicorn

from test_h044_supervised_isolated import private_destination, supervisor, storage
from test_snapshot_v3_contract import v3
from tls_ephemeral_fixture import generate_loopback_tls_pair
from integracao_bd_dominio import https_client, https_receiver, sftp_payload


@pytest.fixture
def tls_service(tmp_path):
    delivered = []

    async def delivery(payload, sender, nonce):
        delivered.append((payload, sender, nonce))
        return 'published'

    app = https_receiver._create_app(
        credentials={('synthetic', 'key'): (b'x' * 32, {1, 2})},
        allow_v3=True,
        delivery=delivery,
    )
    cert, key = generate_loopback_tls_pair(tmp_path / 'tls')
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(('127.0.0.1', 0))
    listener.listen()
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(
        app, host='127.0.0.1', port=port, ssl_certfile=str(cert),
        ssl_keyfile=str(key), log_level='critical', access_log=False,
    ))
    thread = threading.Thread(
        target=lambda: asyncio.run(server.serve(sockets=[listener])), daemon=True
    )
    thread.start()
    deadline = time.monotonic() + 5
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=2)
        listener.close()
        raise RuntimeError('synthetic HTTPS receiver did not start')
    try:
        yield type('TLSService', (), {
            'url': f'https://localhost:{port}/ingest',
            'cert': cert,
            'delivered': delivered,
        })()
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        if thread.is_alive():
            server.force_exit = True
            thread.join(timeout=2)
        listener.close()


def test_supervisor_worker_ntfs_real_https(private_destination, monkeypatch, capsys, tls_service):
    folder, _, _ = private_destination
    worker = Path(__file__).with_name('i254_cross_worker.py')
    ca = tls_service.cert
    real_supervise = supervisor.supervise
    def actual_supervision(command, payload, timeout):
        return real_supervise([sys.executable, '-I', '-B', str(worker)], payload, timeout)
    monkeypatch.setattr(supervisor, 'supervise', actual_supervision)
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    def prompt(text):
        if 'Destino' in text: return str(folder)
        if 'HMAC' in text: return '78' * 32
        if 'file_identity' in text: return r'C:\dados\base.db'
        if 'database' in text: return 'banco'
        if 'server' in text: return 'engine'
        if 'uid' in text: return 'EXTERNO'
        return 'synthetic'
    monkeypatch.setattr(supervisor.getpass, 'getpass', prompt)
    result = supervisor.main(['--execucao-autorizada', '--modo', 'extracao-isolada', '--empresa', '1', '--empresa', '2',
        '--data-base', '2026-11-30', '--contrato', 'json-v3', '--snapshot-version', '3',
        '--fonte-aso', 'monitoramento_saude', '--enviar-https', '--https-url', tls_service.url,
        '--https-sender-id', 'synthetic', '--https-key-id', 'key', '--https-ca-file', str(ca)])
    out = capsys.readouterr().out
    assert result == 0, out
    assert len(tls_service.delivered) == 1
    assert 'publicação na inbox' in out


def test_real_supervised_worker_failure_prevents_sender(private_destination, monkeypatch, capsys):
    folder, sid, parent = private_destination
    prior = v3.__wrapped__()
    storage.write_private_snapshot(folder, json.dumps(prior).encode(), operator_sid=sid,
                                   operational_dirs=[parent / 'operacional'], allow_v3=True)
    worker = Path(__file__).with_name('i254_cross_worker.py')
    original = supervisor.supervise
    monkeypatch.setattr(supervisor, 'supervise', lambda command, payload, timeout: original([sys.executable, '-I', '-B', str(worker)], payload, timeout))
    monkeypatch.setattr(supervisor, '_hidden_console_ready', lambda: True)
    monkeypatch.setenv('IBD_CROSS_SYNTHETIC_FAILURE', 'yes')
    def prompt(text):
        if 'HMAC' in text: raise AssertionError('sender chamado após falha')
        if 'Destino' in text: return str(folder)
        if 'file_identity' in text: return r'C:\dados\base.db'
        if 'database' in text: return 'banco'
        if 'server' in text: return 'engine'
        if 'uid' in text: return 'EXTERNO'
        return 'synthetic'
    monkeypatch.setattr(supervisor.getpass, 'getpass', prompt)
    assert supervisor.main(['--execucao-autorizada', '--modo', 'extracao-isolada', '--empresa', '1', '--empresa', '2',
        '--data-base', '2026-11-30', '--contrato', 'json-v3', '--snapshot-version', '3',
        '--fonte-aso', 'monitoramento_saude', '--enviar-https', '--https-url', 'https://localhost:18443/ingest',
        '--https-sender-id', 'synthetic', '--https-key-id', 'key']) == 2
    assert 'INCONCLUSIVO' in capsys.readouterr().out
    assert storage.read_private_snapshot(folder, prior['snapshot_id'], operator_sid=sid,
                                         operational_dirs=[parent / 'operacional'], allow_v3=True) == prior


def test_real_https_rejects_corrupted_content(tls_service):
    item = sftp_payload.from_private_snapshot(v3.__wrapped__(), allow_v3=True)
    sh = hashlib.sha256(item.snapshot).hexdigest()
    mh = hashlib.sha256(item.manifest).hexdigest()
    timestamp, nonce = str(int(time.time())), 'd' * 64
    fields = ('POST', '/ingest', 'synthetic', 'key', item.snapshot_id, sh, mh, timestamp, nonce)
    signature = hmac.new(b'x' * 32, https_client.canonical_request(*fields), 'sha256').hexdigest()
    headers = {'Content-Type': 'application/vnd.ibd.snapshot-pair', 'X-IBD-Sender': 'synthetic',
               'X-IBD-Key': 'key', 'X-IBD-Snapshot': item.snapshot_id, 'X-IBD-Snapshot-SHA256': sh,
               'X-IBD-Manifest-SHA256': mh, 'X-IBD-Timestamp': timestamp, 'X-IBD-Nonce': nonce,
               'X-IBD-Signature': signature}
    ca = tls_service.cert
    port = int(tls_service.url.rsplit(':', 1)[1].split('/', 1)[0])
    conn = http.client.HTTPSConnection('localhost', port, context=ssl.create_default_context(cafile=str(ca)), timeout=5)
    try:
        conn.request('POST', '/ingest', len(item.manifest).to_bytes(4, 'big') + item.manifest + item.snapshot + b'x', headers)
        response = conn.getresponse()
        response.read()
        assert response.status == 400
    finally:
        conn.close()


def test_real_tls_rejects_untrusted_and_wrong_hostname(tls_service):
    item = sftp_payload.from_private_snapshot(v3.__wrapped__(), allow_v3=True)
    ca = tls_service.cert
    port = int(tls_service.url.rsplit(':', 1)[1].split('/', 1)[0])
    for host, cafile in (('localhost', None), ('127.0.0.1', str(ca))):
        with pytest.raises(https_client.DeliveryError):
            https_client.send(item, url=f'https://{host}:{port}/ingest', sender_id='synthetic',
                              key_id='key', secret=b'x'*32, allow_v3=True, cafile=cafile)
