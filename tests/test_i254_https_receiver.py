import hashlib
import hmac
import json
import time

import pytest
from fastapi.testclient import TestClient

from integracao_bd_dominio import https_client, https_receiver, sftp_payload
from test_snapshot_v3_contract import v3


SECRET = b's' * 32


def request_parts():
    item = sftp_payload.from_private_snapshot(v3.__wrapped__(), allow_v3=True)
    snapshot_hash = hashlib.sha256(item.snapshot).hexdigest()
    manifest_hash = hashlib.sha256(item.manifest).hexdigest()
    timestamp, nonce = str(int(time.time())), 'a' * 64
    fields = ('POST', '/ingest', 'sender', 'key', item.snapshot_id, snapshot_hash, manifest_hash, timestamp, nonce)
    signature = hmac.new(SECRET, ('\n'.join(fields) + '\n').encode('ascii'), 'sha256').hexdigest()
    headers = {'content-type': 'application/vnd.ibd.snapshot-pair', 'x-ibd-sender': 'sender',
               'x-ibd-key': 'key', 'x-ibd-snapshot': item.snapshot_id,
               'x-ibd-snapshot-sha256': snapshot_hash, 'x-ibd-manifest-sha256': manifest_hash,
               'x-ibd-timestamp': timestamp, 'x-ibd-nonce': nonce, 'x-ibd-signature': signature}
    return item, headers, len(item.manifest).to_bytes(4, 'big') + item.manifest + item.snapshot


def app(delivery=None, companies=None, allow_v3=True):
    return https_receiver._create_app(credentials={('sender', 'key'): (SECRET, companies or {1, 2})},
                                      allow_v3=allow_v3, delivery=delivery)


def test_authenticated_payload_delivered_only_to_injected_interface():
    item, headers, body = request_parts()
    received = []
    async def delivery(value, sender, nonce):
        received.append((value, sender, nonce))
        return 'published'
    response = TestClient(app(delivery)).post('/ingest', headers=headers, content=body)
    assert response.status_code == 201
    assert response.json() == {'status': 'published', 'snapshot_id': item.snapshot_id}
    assert received == [(item, 'sender', 'a' * 64)]


def test_default_fails_closed_after_valid_request():
    _, headers, body = request_parts()
    assert TestClient(app()).post('/ingest', headers=headers, content=body).status_code == 503


@pytest.mark.parametrize('header,value', [('x-ibd-signature', '0' * 64), ('x-ibd-key', 'wrong'),
                                          ('x-ibd-timestamp', '1'), ('x-ibd-nonce', 'x')])
def test_bad_authentication_rejected(header, value):
    _, headers, body = request_parts()
    headers[header] = value
    assert TestClient(app()).post('/ingest', headers=headers, content=body).status_code == 401


def test_scope_v3_and_corruption_are_rejected():
    _, headers, body = request_parts()
    assert TestClient(app(companies={999})).post('/ingest', headers=headers, content=body).status_code == 403
    assert TestClient(app(allow_v3=False)).post('/ingest', headers=headers, content=body).status_code == 400
    assert TestClient(app()).post('/ingest', headers=headers, content=body + b'x').status_code == 400


def test_duplicate_headers_rejected():
    _, headers, body = request_parts()
    pairs = list(headers.items()) + [('x-ibd-key', 'key')]
    assert TestClient(app()).post('/ingest', headers=pairs, content=body).status_code == 400


def test_body_limit_is_enforced(monkeypatch):
    _, headers, body = request_parts()
    class Limits:
        snapshot_bytes = 1
    monkeypatch.setattr(https_receiver, 'data_limits', lambda: Limits())
    assert TestClient(app()).post('/ingest', headers=headers, content=body + b'x' * 2053).status_code == 413


def test_delivery_timeout_fails_closed():
    import asyncio
    async def slow(*args):
        await asyncio.sleep(1)
        return 'published'
    _, headers, body = request_parts()
    target = https_receiver._create_app(credentials={('sender', 'key'): (SECRET, {1, 2})},
                                        allow_v3=True, delivery=slow, timeout=0.01)
    assert TestClient(target).post('/ingest', headers=headers, content=body).status_code == 503


def test_actual_client_protocol_against_asgi_receiver(monkeypatch):
    item, _, _ = request_parts()
    received = []
    async def delivery(value, sender, nonce):
        received.append(value)
        return 'published'
    client = TestClient(app(delivery))
    class Adapter:
        def __init__(self, *args, **kwargs):
            pass
        def request(self, method, path, body, headers):
            self.response = client.request(method, path, content=body, headers=headers)
        def getresponse(self):
            response = self.response
            class Response:
                status = response.status_code
                def read(self, size):
                    return response.content[:size]
            return Response()
        def close(self):
            pass
    monkeypatch.setattr(https_client.http.client, 'HTTPSConnection', Adapter)
    # The adapter and ASGI client live in this process; retain this as a
    # blocking transport contract test while supervision has real-process tests.
    assert https_client._send_blocking(item, url='https://localhost/ingest', sender_id='sender', key_id='key',
                                       secret=SECRET, allow_v3=True) == 'published'
    assert received == [item]
