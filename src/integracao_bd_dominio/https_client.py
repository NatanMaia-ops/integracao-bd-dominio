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


class DeliveryError(RuntimeError):
    """Resultado não confirmado; detalhes da conexão não são divulgados."""


def canonical_request(method, path, sender_id, key_id, snapshot_id, snapshot_hash, manifest_hash, timestamp, nonce):
    fields = (method, path, sender_id, key_id, snapshot_id, snapshot_hash, manifest_hash, timestamp, nonce)
    if any(type(value) is not str or not value.isascii() or '\n' in value or '\r' in value for value in fields):
        raise ValueError('Campos de assinatura inválidos')
    return ('\n'.join(fields) + '\n').encode('ascii')


def _send_blocking(payload, *, url, sender_id, key_id, secret, allow_v3=False, timeout=30, cafile=None):
    if type(payload) is not ValidatedPayload:
        raise ValueError('Carga inválida')
    payload = validate_payload(payload.snapshot, payload.manifest, payload.snapshot_id, allow_v3=allow_v3)
    if type(secret) is not bytes or not 32 <= len(secret) <= 1024:
        raise ValueError('Credencial inválida')
    if any(type(value) is not str or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', value) for value in (sender_id, key_id)):
        raise ValueError('Identidade inválida')
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 300:
        raise ValueError('Timeout inválido')
    if type(url) is not str or any(ord(c) < 33 or ord(c) > 126 for c in url):
        raise ValueError('URL inválida')
    try:
        target = urlsplit(url)
        port = target.port
    except ValueError:
        raise ValueError('URL inválida') from None
    if (target.scheme != 'https' or not target.hostname or target.username is not None
            or target.password is not None or target.query or target.fragment
            or not re.fullmatch(r'/[A-Za-z0-9_/-]{1,255}', target.path)
            or '//' in target.path or '/..' in target.path):
        raise ValueError('URL inválida')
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
        context = ssl.create_default_context(cafile=cafile)
        connection = http.client.HTTPSConnection(target.hostname, port=port, timeout=timeout, context=context)
        connection.request('POST', target.path, body=body, headers=headers)
        response = connection.getresponse()
        if response.status not in (200, 201):
            raise DeliveryError('Publicação não confirmada')
        raw = response.read(4097)
        if len(raw) > 4096:
            raise DeliveryError('Resposta inválida')
        result = json.loads(raw)
        if (type(result) is not dict or set(result) != {'status', 'snapshot_id'}
                or result['snapshot_id'] != payload.snapshot_id
                or (response.status, result['status']) not in ((201, 'published'), (200, 'duplicate'))):
            raise DeliveryError('Resposta inválida')
        return result['status']
    except DeliveryError:
        raise
    except (OSError, ValueError, http.client.HTTPException, UnicodeError):
        raise DeliveryError('Publicação não confirmada') from None
    finally:
        if connection is not None:
            connection.close()


def _transport_worker(channel, payload, options):
    try:
        result = _send_blocking(payload, **options)
        channel.send_bytes(result.encode('ascii'))
    except ValueError:
        channel.send_bytes(b'invalid')
    except BaseException:
        try:
            channel.send_bytes(b'error')
        except (OSError, EOFError):
            pass
    finally:
        channel.close()


def _supervise(worker, args, global_timeout):
    deadline = time.monotonic() + global_timeout
    context = multiprocessing.get_context('spawn')
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=worker, args=(sender, *args))
    started = False
    try:
        process.start()
        started = True
        sender.close()
        process.join(max(0, deadline - time.monotonic()))
        if process.is_alive() or time.monotonic() >= deadline:
            raise DeliveryError('Publicação não confirmada')
        if process.exitcode != 0 or not receiver.poll():
            raise DeliveryError('Publicação não confirmada')
        try:
            result = receiver.recv_bytes(64)
        except (EOFError, OSError):
            raise DeliveryError('Publicação não confirmada') from None
        if time.monotonic() >= deadline:
            raise DeliveryError('Publicação não confirmada')
        if result == b'invalid':
            raise ValueError('Parâmetros de envio inválidos')
        if result not in (b'published', b'duplicate'):
            raise DeliveryError('Publicação não confirmada')
        return result.decode('ascii')
    except (OSError, RuntimeError):
        raise DeliveryError('Publicação não confirmada') from None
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
        raise ValueError('Prazo global inválido')
    options = dict(url=url, sender_id=sender_id, key_id=key_id, secret=secret,
                   allow_v3=allow_v3, timeout=timeout, cafile=cafile)
    return _supervise(_transport_worker, (payload, options), global_timeout)
