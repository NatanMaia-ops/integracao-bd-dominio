"""Testes sintéticos direcionados dos códigos de diagnóstico sanitizados do envio HTTPS."""
from __future__ import annotations

import importlib.util
import json
import os
import socket
import ssl
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from integracao_bd_dominio import https_client, sftp_payload
from test_snapshot_v3_contract import v3

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('diag_send_private', ROOT / 'scripts' / 'send_private_https.py')
send_private_mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(send_private_mod)

SECRET_HEX = 'ab' * 32
SECRET_BYTES = bytes.fromhex(SECRET_HEX)


def _sample_payload():
    return sftp_payload.from_private_snapshot(v3.__wrapped__(), allow_v3=True)


class _FakeResponse:
    def __init__(self, status, body=b''):
        self.status = status
        self.body = body

    def read(self, size):
        return self.body[:size]


class _FakeConn:
    def __init__(self, *, status=201, body=b'', error=None):
        self.status = status
        self.body = body
        self.error = error
        self.closed = False

    def request(self, method, path, body, headers):
        if self.error is not None:
            raise self.error

    def getresponse(self):
        return _FakeResponse(self.status, self.body)

    def close(self):
        self.closed = True


# Funções top-level necessárias para multiprocessing 'spawn' (Windows e Linux)
def _spawn_worker_timeout(channel):
    time.sleep(5)
    channel.send_bytes(b'published')


def _spawn_worker_crash(channel):
    os._exit(9)


def _spawn_worker_http_401(channel):
    channel.send_bytes(b'error:http_status_401')


def _spawn_worker_tls(channel):
    channel.send_bytes(b'error:falha_tls')


def _spawn_worker_secret_leak_attempt(channel):
    channel.send_bytes(b'error:SECRET_HMAC_LEAK_ATTEMPT')


def test_blocking_credential_and_payload_codes():
    item = _sample_payload()
    with pytest.raises(https_client.InvalidDeliveryConfigError) as e_cred:
        https_client._send_blocking(item, url='https://example.test/ingest', sender_id='ra-servidor',
                                    key_id='ra-key-01', secret=b'short', allow_v3=True)
    assert e_cred.value.code == 'credencial_invalida'

    with pytest.raises(https_client.InvalidDeliveryConfigError) as e_payload:
        https_client._send_blocking(item, url='https://example.test/ingest', sender_id='ra-servidor',
                                    key_id='ra-key-01', secret=SECRET_BYTES, allow_v3=False)
    assert e_payload.value.code == 'escopo_ou_payload_incompativel'

    with pytest.raises(https_client.InvalidDeliveryConfigError) as e_url:
        https_client._send_blocking(item, url='http://example.test/ingest', sender_id='ra-servidor',
                                    key_id='ra-key-01', secret=SECRET_BYTES, allow_v3=True)
    assert e_url.value.code == 'url_invalida'


@pytest.mark.parametrize('status', [400, 401, 403, 404, 405, 413, 502, 503])
def test_blocking_http_status_codes_are_distinct_and_sanitized(monkeypatch, status):
    conn = _FakeConn(status=status, body=b'{"detail":"DADO_PESSOAL_E_SEGREDO"}')
    monkeypatch.setattr(https_client.http.client, 'HTTPSConnection', lambda *a, **kw: conn)
    with pytest.raises(https_client.DeliveryError) as exc:
        https_client._send_blocking(_sample_payload(), url='https://example.test/ingest',
                                    sender_id='ra-servidor', key_id='ra-key-01',
                                    secret=SECRET_BYTES, allow_v3=True)
    assert exc.value.code == f'http_status_{status}'
    assert 'DADO_PESSOAL' not in str(exc.value)
    assert conn.closed


def test_blocking_tls_connection_and_invalid_response_codes(monkeypatch):
    # Falha TLS (handshake/certificado)
    conn_tls = _FakeConn(error=ssl.SSLCertVerificationError('CA_PRIVADA_DETALHE'))
    monkeypatch.setattr(https_client.http.client, 'HTTPSConnection', lambda *a, **kw: conn_tls)
    with pytest.raises(https_client.DeliveryError) as e_tls:
        https_client._send_blocking(_sample_payload(), url='https://example.test/ingest',
                                    sender_id='ra-servidor', key_id='ra-key-01',
                                    secret=SECRET_BYTES, allow_v3=True)
    assert e_tls.value.code == 'falha_tls'
    assert 'CA_PRIVADA_DETALHE' not in str(e_tls.value)

    # Falha TLS na criação do contexto (cafile inexistente)
    with pytest.raises(https_client.DeliveryError) as e_ca:
        https_client._send_blocking(_sample_payload(), url='https://example.test/ingest',
                                    sender_id='ra-servidor', key_id='ra-key-01',
                                    secret=SECRET_BYTES, allow_v3=True, cafile='/caminho/inexistente/ca.pem')
    assert e_ca.value.code == 'falha_tls'

    # Falha de conexão
    conn_net = _FakeConn(error=socket.timeout('IP_INTERNO_10_0_0_1'))
    monkeypatch.setattr(https_client.http.client, 'HTTPSConnection', lambda *a, **kw: conn_net)
    with pytest.raises(https_client.DeliveryError) as e_net:
        https_client._send_blocking(_sample_payload(), url='https://example.test/ingest',
                                    sender_id='ra-servidor', key_id='ra-key-01',
                                    secret=SECRET_BYTES, allow_v3=True)
    assert e_net.value.code == 'falha_conexao'
    assert 'IP_INTERNO' not in str(e_net.value)

    # Resposta inválida (JSON corrompido ou snapshot_id divergente)
    conn_bad = _FakeConn(status=201, body=b'RAW_HTML_COM_SEGREDO')
    monkeypatch.setattr(https_client.http.client, 'HTTPSConnection', lambda *a, **kw: conn_bad)
    with pytest.raises(https_client.DeliveryError) as e_resp:
        https_client._send_blocking(_sample_payload(), url='https://example.test/ingest',
                                    sender_id='ra-servidor', key_id='ra-key-01',
                                    secret=SECRET_BYTES, allow_v3=True)
    assert e_resp.value.code == 'resposta_invalida'
    assert 'RAW_HTML' not in str(e_resp.value)


def test_spawn_supervision_diagnostic_codes_and_sanitization():
    # Timeout do subprocesso spawn
    with pytest.raises(https_client.DeliveryError) as e_to:
        https_client._supervise(_spawn_worker_timeout, (), 0.4)
    assert e_to.value.code == 'subprocesso_timeout'

    # Falha de inicialização / saída anormal do subprocesso spawn
    with pytest.raises(https_client.DeliveryError) as e_crash:
        https_client._supervise(_spawn_worker_crash, (), 5)
    assert e_crash.value.code == 'subprocesso_inicializacao_falhou'

    # Propagação sanitizada de HTTP 401 e falha TLS via pipe spawn
    with pytest.raises(https_client.DeliveryError) as e_401:
        https_client._supervise(_spawn_worker_http_401, (), 5)
    assert e_401.value.code == 'http_status_401'

    with pytest.raises(https_client.DeliveryError) as e_tls:
        https_client._supervise(_spawn_worker_tls, (), 5)
    assert e_tls.value.code == 'falha_tls'

    # Token fora da allowlist nunca vaza
    with pytest.raises(https_client.DeliveryError) as e_leak:
        https_client._supervise(_spawn_worker_secret_leak_attempt, (), 5)
    assert e_leak.value.code == 'erro_transporte'
    assert 'SECRET_HMAC' not in str(e_leak.value)

    # Credencial inválida propagada via spawn real em https_client.send
    with pytest.raises(https_client.InvalidDeliveryConfigError) as e_cred_spawn:
        https_client.send(_sample_payload(), url='https://example.test/ingest',
                          sender_id='ra-servidor', key_id='ra-key-01',
                          secret=b'curta', allow_v3=True, global_timeout=5)
    assert e_cred_spawn.value.code == 'credencial_invalida'


def test_send_private_cli_prints_only_sanitized_diagnostic_code(monkeypatch):
    fake_private = SimpleNamespace(
        _api=lambda: (),
        _current_sid=lambda: 'S-1-5-21-1-2-3-1000',
    )
    fake_sqlite = SimpleNamespace(
        _load=lambda _name: fake_private,
        capture_private_payload=lambda *_a, **_kw: _sample_payload(),
    )
    monkeypatch.setattr(send_private_mod, '_load_private', lambda: fake_sqlite)

    argv = [
        '--diretorio', r'C:\IBD-Lab\IBD-HOMOLOGACAO-r01',
        '--snapshot-id', _sample_payload().snapshot_id,
        '--diretorio-operacional', r'C:\Projetos\integracao-bd-dominio',
        '--empresa', '1', '--empresa', '2',
        '--versao', '3', '--fonte-aso', 'monitoramento_saude',
        '--url', 'https://example.test/ingest',
        '--sender-id', 'ra-servidor', '--key-id', 'ra-key-01',
    ]

    # 1) Credencial não-hexadecimal -> codigo=credencial_invalida (sem vazar a entrada)
    monkeypatch.setattr(send_private_mod.getpass, 'getpass', lambda _p: 'NAO_HEX_SEGREDO_123')
    with pytest.raises(SystemExit) as e1:
        send_private_mod.main(argv)
    assert 'codigo=credencial_invalida' in str(e1.value)
    assert 'NAO_HEX_SEGREDO_123' not in str(e1.value)

    # 2) Escopo de empresa divergente -> codigo=escopo_ou_payload_incompativel
    monkeypatch.setattr(send_private_mod.getpass, 'getpass', lambda _p: SECRET_HEX)
    with pytest.raises(SystemExit) as e2:
        send_private_mod.main([x if x != '2' else '999' for x in argv])
    assert 'codigo=escopo_ou_payload_incompativel' in str(e2.value)
    assert SECRET_HEX not in str(e2.value)

    # 3) HTTP 401 do receptor -> codigo=http_status_401
    monkeypatch.setattr(
        send_private_mod.https_client, 'send',
        lambda *_a, **_kw: (_ for _ in ()).throw(https_client.DeliveryError('Publicação não confirmada', code='http_status_401')),
    )
    with pytest.raises(SystemExit) as e3:
        send_private_mod.main(argv)
    assert 'codigo=http_status_401' in str(e3.value)
    assert SECRET_HEX not in str(e3.value)
