import hashlib
import hmac
import json
import socket
import ssl

import pytest

from integracao_bd_dominio import https_client, sftp_payload
from test_snapshot_v3_contract import v3


def payload():
    return sftp_payload.from_private_snapshot(v3.__wrapped__(), allow_v3=True)


class Response:
    def __init__(self, status, body):
        self.status, self.body = status, body

    def read(self, size):
        return self.body[:size]


class Connection:
    def __init__(self, status=201, body=b'', error=None):
        self.status, self.body, self.error, self.closed = status, body, error, False

    def request(self, method, path, body, headers):
        self.sent = (method, path, body, headers)
        if self.error:
            raise self.error

    def getresponse(self):
        return Response(self.status, self.body)

    def close(self):
        self.closed = True


def test_sends_exact_validated_bytes_and_signed_fields(monkeypatch):
    item = payload()
    conn = Connection(body=json.dumps({'status': 'published', 'snapshot_id': item.snapshot_id}).encode())
    monkeypatch.setattr(https_client.http.client, 'HTTPSConnection', lambda *a, **kw: conn)
    result = https_client._send_blocking(item, url='https://example.test/ingest', sender_id='sender1', key_id='key1', secret=b'x' * 32, allow_v3=True)
    method, path, body, headers = conn.sent
    size = int.from_bytes(body[:4], 'big')
    assert body[4:4 + size] == item.manifest
    assert body[4 + size:] == item.snapshot
    fields = [method, path, headers['X-IBD-Sender'], headers['X-IBD-Key'], item.snapshot_id,
              hashlib.sha256(item.snapshot).hexdigest(), hashlib.sha256(item.manifest).hexdigest(),
              headers['X-IBD-Timestamp'], headers['X-IBD-Nonce']]
    assert hmac.compare_digest(headers['X-IBD-Signature'], hmac.new(b'x' * 32, ('\n'.join(fields) + '\n').encode('ascii'), 'sha256').hexdigest())
    assert result == 'published' and conn.closed


@pytest.mark.parametrize('status', [301, 302, 307, 308, 401, 500])
def test_rejects_responses_without_following_redirects(monkeypatch, status):
    conn = Connection(status=status)
    monkeypatch.setattr(https_client.http.client, 'HTTPSConnection', lambda *a, **kw: conn)
    with pytest.raises(https_client.DeliveryError):
        https_client._send_blocking(payload(), url='https://example.test/ingest', sender_id='s', key_id='k', secret=b'x' * 32, allow_v3=True)
    assert conn.closed


def test_timeout_is_sanitized_and_closes(monkeypatch):
    conn = Connection(error=socket.timeout('private details'))
    monkeypatch.setattr(https_client.http.client, 'HTTPSConnection', lambda *a, **kw: conn)
    with pytest.raises(https_client.DeliveryError) as error:
        https_client._send_blocking(payload(), url='https://example.test/ingest', sender_id='s', key_id='k', secret=b'x' * 32, allow_v3=True)
    assert 'private details' not in str(error.value) and conn.closed


@pytest.mark.parametrize('url', ['http://example.test/ingest', 'https://user:secret@example.test/ingest', 'https://example.test/ingest?q=1'])
def test_rejects_unsafe_urls(url):
    with pytest.raises(ValueError):
        https_client._send_blocking(payload(), url=url, sender_id='s', key_id='k', secret=b'x' * 32, allow_v3=True)


def test_revalidates_payload_and_requires_v3_optin():
    item = payload()
    with pytest.raises(ValueError):
        https_client._send_blocking(item, url='https://example.test/ingest', sender_id='s', key_id='k', secret=b'x' * 32)


@pytest.mark.parametrize('failure', [ssl.SSLCertVerificationError('untrusted'), ssl.CertificateError('hostname mismatch')])
def test_tls_verification_failure_is_sanitized(monkeypatch, failure):
    conn = Connection(error=failure)
    monkeypatch.setattr(https_client.http.client, 'HTTPSConnection', lambda *a, **kw: conn)
    with pytest.raises(https_client.DeliveryError) as error:
        https_client._send_blocking(payload(), url='https://example.test/ingest', sender_id='s', key_id='k', secret=b'x' * 32, allow_v3=True)
    assert 'untrusted' not in str(error.value) and 'hostname' not in str(error.value)
    assert conn.closed


def test_default_tls_context_requires_certificate_and_hostname(monkeypatch):
    item = payload()
    conn = Connection(body=json.dumps({'status': 'published', 'snapshot_id': item.snapshot_id}).encode())
    def connect(host, *, port, timeout, context):
        assert host == 'example.test'
        assert timeout == 12
        assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
        return conn
    monkeypatch.setattr(https_client.http.client, 'HTTPSConnection', connect)
    assert https_client._send_blocking(item, url='https://example.test/ingest', sender_id='s', key_id='k', secret=b'x' * 32, allow_v3=True, timeout=12) == 'published'


def test_public_send_spawn_rejects_invalid_url_without_network():
    with pytest.raises(ValueError):
        https_client.send(payload(), url='http://example.test/ingest', sender_id='s', key_id='k',
                          secret=b'x' * 32, allow_v3=True, global_timeout=5)
