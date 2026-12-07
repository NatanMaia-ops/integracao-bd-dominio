"""Receptor de protocolo HTTPS; publicação operacional permanece bloqueada."""
import asyncio
import hashlib
import hmac
import json
import re
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from integracao_bd_dominio.https_client import canonical_request
from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio.sftp_payload import validate_payload


_NAMES = ('sender', 'key', 'snapshot', 'snapshot-sha256', 'manifest-sha256',
          'timestamp', 'nonce', 'signature')


def create_app():
    """Entrada padrão: nenhuma credencial ou publicação é habilitada."""
    return _create_app(credentials={}, allow_v3=False)


def _create_app(*, credentials, allow_v3=False, delivery=None, max_concurrent=2, timeout=30):
    """Interface interna de ensaio; a implementação persistente ainda não existe."""
    if type(allow_v3) is not bool or type(max_concurrent) is not int or not 1 <= max_concurrent <= 32:
        raise ValueError('Configuração inválida')
    if type(timeout) not in (int, float) or not 0 < timeout <= 300:
        raise ValueError('Timeout inválido')
    keys = {}
    for (sender, key), (secret, companies) in credentials.items():
        if (not all(isinstance(x, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,64}', x) for x in (sender, key))
                or type(secret) is not bytes or not 32 <= len(secret) <= 1024
                or not companies or any(type(x) is not int or x < 0 for x in companies)):
            raise ValueError('Credenciais inválidas')
        keys[(sender, key)] = (secret, frozenset(companies))
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    slots = asyncio.Semaphore(max_concurrent)

    @app.get('/health')
    async def health():
        return {'status': 'ok'}

    def error(status):
        return JSONResponse({'detail': 'Entrega não aceita'}, status_code=status)

    async def handle(request):
        if request.scope.get('query_string') or request.headers.get('content-type') != 'application/vnd.ibd.snapshot-pair':
            return error(400)
        values = {}
        for name in _NAMES:
            parts = request.headers.getlist('x-ibd-' + name)
            if len(parts) != 1:
                return error(400)
            values[name] = parts[0]
        if (not all(re.fullmatch(r'[A-Za-z0-9_-]{1,64}', values[x]) for x in ('sender', 'key'))
                or not re.fullmatch(r'[0-9a-f-]{36}', values['snapshot'])
                or not all(re.fullmatch(r'[0-9a-f]{64}', values[x]) for x in ('snapshot-sha256', 'manifest-sha256', 'nonce', 'signature'))
                or not re.fullmatch(r'[1-9][0-9]{0,10}', values['timestamp'])):
            return error(401)
        credential = keys.get((values['sender'], values['key']))
        if credential is None or abs(time.time() - int(values['timestamp'])) > 300:
            return error(401)
        fields = ('POST', '/ingest', values['sender'], values['key'], values['snapshot'],
                  values['snapshot-sha256'], values['manifest-sha256'], values['timestamp'], values['nonce'])
        signature = hmac.new(credential[0], canonical_request(*fields), 'sha256').hexdigest()
        if not hmac.compare_digest(signature, values['signature']):
            return error(401)
        limit = data_limits().snapshot_bytes + 2052
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                return error(413)
            chunks.append(chunk)
        body = b''.join(chunks)
        if len(body) < 4:
            return error(400)
        manifest_size = int.from_bytes(body[:4], 'big')
        if not 1 <= manifest_size <= 2048 or len(body) <= 4 + manifest_size:
            return error(400)
        manifest, snapshot = body[4:4 + manifest_size], body[4 + manifest_size:]
        if (not hmac.compare_digest(hashlib.sha256(snapshot).hexdigest(), values['snapshot-sha256'])
                or not hmac.compare_digest(hashlib.sha256(manifest).hexdigest(), values['manifest-sha256'])):
            return error(400)
        try:
            payload = validate_payload(snapshot, manifest, values['snapshot'], allow_v3=allow_v3)
            companies = {row['codi_emp'] for row in json.loads(snapshot)['companies']}
        except (ValueError, TypeError, KeyError, RecursionError):
            return error(400)
        if not companies <= credential[1]:
            return error(403)
        if delivery is None:
            return error(503)
        authenticated = getattr(delivery, 'deliver_authenticated', None)
        result = (await authenticated(payload, values['sender'], values['nonce'], int(values['timestamp']))
                  if authenticated is not None else await delivery(payload, values['sender'], values['nonce']))
        if result not in ('published', 'duplicate'):
            return error(503)
        return JSONResponse({'status': result, 'snapshot_id': payload.snapshot_id},
                            status_code=201 if result == 'published' else 200)

    @app.post('/ingest')
    async def ingest(request: Request):
        if slots.locked():
            return error(503)
        async with slots:
            try:
                return await asyncio.wait_for(handle(request), timeout=timeout)
            except (asyncio.TimeoutError, Exception):
                return error(503)

    return app
