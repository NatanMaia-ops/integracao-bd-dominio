"""Cliente HTTPS para cargas capturadas; não acessa arquivos de origem."""
import hashlib
import hmac
import http.client
import json
import math
import multiprocessing
import re
import secrets
import ssl
import time
from urllib.parse import urlsplit

from integracao_bd_dominio.sftp_payload import ValidatedPayload, validate_payload

_ALLOWED_INVALID_CODES = frozenset({
    'credencial_invalida',
    'escopo_ou_payload_incompativel',
    'url_invalida',
    'parametro_invalido',
})
_ALLOWED_DELIVERY_CODES = frozenset({
    'falha_tls',
    'falha_conexao',
    'resposta_invalida',
    'subprocesso_inicializacao_falhou',
    'subprocesso_timeout',
    'erro_transporte',
})
_HTTP_STATUS_CODE_RE = re.compile(r'^http_status_([1-5][0-9]{2})$')


def is_allowed_diagnostic_code(code):
    return (
        type(code) is str
        and (
            code in _ALLOWED_INVALID_CODES
            or code in _ALLOWED_DELIVERY_CODES
            or _HTTP_STATUS_CODE_RE.fullmatch(code) is not None
        )
    )


class InvalidDeliveryConfigError(ValueError):
    """Parâmetro, credencial, escopo ou payload inválido, com código sanitizado."""

    def __init__(self, message='Parâmetros de envio inválidos', *, code='parametro_invalido'):
        super().__init__(message)
        self.code = code if code in _ALLOWED_INVALID_CODES else 'parametro_invalido'


class DeliveryError(RuntimeError):
    """Resultado não confirmado; detalhes da conexão não são divulgados."""

    def __init__(self, message='Publicação não confirmada', *, code='erro_transporte'):
        super().__init__(message)
        self.code = code if is_allowed_diagnostic_code(code) else 'erro_transporte'


def canonical_request(method, path, sender_id, key_id, snapshot_id, snapshot_hash, manifest_hash, timestamp, nonce):
    fields = (method, path, sender_id, key_id, snapshot_id, snapshot_hash, manifest_hash, timestamp, nonce)
    if any(type(value) is not str or not value.isascii() or '\n' in value or '\r' in value for value in fields):
        raise InvalidDeliveryConfigError('Campos de assinatura inválidos', code='parametro_invalido')
    return ('\n'.join(fields) + '\n').encode('ascii')


def _send_blocking(payload, *, url, sender_id, key_id, secret, allow_v3=False, timeout=30, cafile=None):
    if type(payload) is not ValidatedPayload:
        raise InvalidDeliveryConfigError('Carga inválida', code='escopo_ou_payload_incompativel')
    try:
        payload = validate_payload(payload.snapshot, payload.manifest, payload.snapshot_id, allow_v3=allow_v3)
    except ValueError:
        raise InvalidDeliveryConfigError('Carga incompatível', code='escopo_ou_payload_incompativel') from None
    if type(secret) is not bytes or not 32 <= len(secret) <= 1024:
        raise InvalidDeliveryConfigError('Credencial inválida', code='credencial_invalida')
    if any(type(value) is not str or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', value) for value in (sender_id, key_id)):
        raise InvalidDeliveryConfigError('Identidade inválida', code='credencial_invalida')
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 300:
        raise InvalidDeliveryConfigError('Timeout inválido', code='parametro_invalido')
    if type(url) is not str or any(ord(c) < 33 or ord(c) > 126 for c in url):
        raise InvalidDeliveryConfigError('URL inválida', code='url_invalida')
    try:
        target = urlsplit(url)
        port = target.port
    except ValueError:
        raise InvalidDeliveryConfigError('URL inválida', code='url_invalida') from None
    if (target.scheme != 'https' or not target.hostname or target.username is not None
            or target.password is not None or target.query or target.fragment
            or not re.fullmatch(r'/[A-Za-z0-9_/-]{1,255}', target.path)
            or '//' in target.path or '/..' in target.path):
        raise InvalidDeliveryConfigError('URL inválida', code='url_invalida')
    snapshot_hash = hashlib.sha256(payload.snapshot).hexdigest()
    manifest_hash = hashlib.sha256(payload.manifest).hexdigest()
    timestamp = str(int(time.time()))
    nonce = secrets.token_hex(32)
    fields = ('POST', target.path, sender_id, key_id, payload.snapshot_id,
              snapshot_hash, manifest_hash, timestamp, nonce)
    signature = hmac.new(secret, canonical_request(*fields), 'sha256').hexdigest()
    headers = {'Content-Type': 'application/vnd.ibd.snapshot-pair',
               'X-IBD-Sender': sender_id, 'X-IBD-Key': key_id,
               'X-IBD-Snapshot': payload.snapshot_id, 'X-IBD-Snapshot-SHA256': snapshot_hash,
               'X-IBD-Manifest-SHA256': manifest_hash, 'X-IBD-Timestamp': timestamp,
               'X-IBD-Nonce': nonce, 'X-IBD-Signature': signature}
    body = len(payload.manifest).to_bytes(4, 'big') + payload.manifest + payload.snapshot
    connection = None
    try:
        try:
            context = ssl.create_default_context(cafile=cafile)
        except (ssl.SSLError, OSError, ValueError):
            raise DeliveryError('Publicação não confirmada', code='falha_tls') from None
        connection = http.client.HTTPSConnection(target.hostname, port=port, timeout=timeout, context=context)
        try:
            connection.request('POST', target.path, body=body, headers=headers)
            response = connection.getresponse()
        except (ssl.SSLError, ssl.CertificateError):
            raise DeliveryError('Publicação não confirmada', code='falha_tls') from None
        except (OSError, http.client.HTTPException):
            raise DeliveryError('Publicação não confirmada', code='falha_conexao') from None
        status = response.status
        if type(status) is not int or not 100 <= status <= 599:
            raise DeliveryError('Resposta inválida', code='resposta_invalida')
        if status not in (200, 201):
            raise DeliveryError('Publicação não confirmada', code=f'http_status_{status}')
        try:
            raw = response.read(4097)
        except (ssl.SSLError, ssl.CertificateError):
            raise DeliveryError('Publicação não confirmada', code='falha_tls') from None
        except (OSError, http.client.HTTPException):
            raise DeliveryError('Publicação não confirmada', code='falha_conexao') from None
        if len(raw) > 4096:
            raise DeliveryError('Resposta inválida', code='resposta_invalida')
        try:
            result = json.loads(raw)
        except (ValueError, UnicodeError):
            raise DeliveryError('Resposta inválida', code='resposta_invalida') from None
        if (type(result) is not dict or set(result) != {'status', 'snapshot_id'}
                or result['snapshot_id'] != payload.snapshot_id
                or (status, result['status']) not in ((201, 'published'), (200, 'duplicate'))):
            raise DeliveryError('Resposta inválida', code='resposta_invalida')
        return result['status']
    except DeliveryError:
        raise
    except (OSError, ValueError, http.client.HTTPException, UnicodeError):
        raise DeliveryError('Publicação não confirmada', code='erro_transporte') from None
    finally:
        if connection is not None:
            connection.close()


def _transport_worker(channel, payload, options):
    try:
        result = _send_blocking(payload, **options)
        channel.send_bytes(result.encode('ascii'))
    except InvalidDeliveryConfigError as exc:
        token = exc.code if exc.code in _ALLOWED_INVALID_CODES else 'parametro_invalido'
        channel.send_bytes(('invalid:' + token).encode('ascii'))
    except ValueError:
        channel.send_bytes(b'invalid:parametro_invalido')
    except DeliveryError as exc:
        token = exc.code if is_allowed_diagnostic_code(exc.code) else 'erro_transporte'
        try:
            channel.send_bytes(('error:' + token).encode('ascii'))
        except (OSError, EOFError):
            pass
    except BaseException:
        try:
            channel.send_bytes(b'error:erro_transporte')
        except (OSError, EOFError):
            pass
    finally:
        channel.close()


def _supervise(worker, args, global_timeout):
    deadline = time.monotonic() + global_timeout
    try:
        context = multiprocessing.get_context('spawn')
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(target=worker, args=(sender, *args))
    except (OSError, RuntimeError, ValueError):
        raise DeliveryError('Publicação não confirmada', code='subprocesso_inicializacao_falhou') from None
    started = False
    try:
        try:
            process.start()
            started = True
        except (OSError, RuntimeError, ValueError):
            raise DeliveryError('Publicação não confirmada', code='subprocesso_inicializacao_falhou') from None
        sender.close()
        process.join(max(0, deadline - time.monotonic()))
        if process.is_alive() or time.monotonic() >= deadline:
            raise DeliveryError('Publicação não confirmada', code='subprocesso_timeout')
        if process.exitcode != 0 or not receiver.poll():
            raise DeliveryError('Publicação não confirmada', code='subprocesso_inicializacao_falhou')
        try:
            result = receiver.recv_bytes(64)
        except (EOFError, OSError):
            raise DeliveryError('Publicação não confirmada', code='erro_transporte') from None
        if time.monotonic() >= deadline:
            raise DeliveryError('Publicação não confirmada', code='subprocesso_timeout')
        if result == b'invalid':
            raise InvalidDeliveryConfigError('Parâmetros de envio inválidos', code='parametro_invalido')
        if result.startswith(b'invalid:'):
            code = result[8:].decode('ascii', errors='replace')
            if code not in _ALLOWED_INVALID_CODES:
                code = 'parametro_invalido'
            raise InvalidDeliveryConfigError('Parâmetros de envio inválidos', code=code)
        if result.startswith(b'error:'):
            code = result[6:].decode('ascii', errors='replace')
            if not is_allowed_diagnostic_code(code):
                code = 'erro_transporte'
            raise DeliveryError('Publicação não confirmada', code=code)
        if result not in (b'published', b'duplicate'):
            raise DeliveryError('Publicação não confirmada', code='erro_transporte')
        return result.decode('ascii')
    except (DeliveryError, InvalidDeliveryConfigError):
        raise
    except (OSError, RuntimeError):
        raise DeliveryError('Publicação não confirmada', code='erro_transporte') from None
    finally:
        sender.close()
        receiver.close()
        if started:
            if process.is_alive():
                process.terminate()
                process.join(1)
                if process.is_alive():
                    process.kill()
                process.join()
            process.close()


def send(payload, *, url, sender_id, key_id, secret, allow_v3=False, timeout=30, cafile=None, global_timeout=60):
    if type(global_timeout) not in (int, float) or not math.isfinite(global_timeout) or not 0 < global_timeout <= 300:
        raise InvalidDeliveryConfigError('Prazo global inválido', code='parametro_invalido')
    options = dict(url=url, sender_id=sender_id, key_id=key_id, secret=secret,
                   allow_v3=allow_v3, timeout=timeout, cafile=cafile)
    return _supervise(_transport_worker, (payload, options), global_timeout)
