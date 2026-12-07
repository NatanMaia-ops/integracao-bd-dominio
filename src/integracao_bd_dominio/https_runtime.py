"""Inicialização explícita do receptor HTTPS em ambiente POSIX provisionado."""
import json
import os
import re
import sqlite3
import stat
from pathlib import Path

from integracao_bd_dominio.config import snapshot_v3_enabled
from integracao_bd_dominio.custody_receipts import _directory
from integracao_bd_dominio.https_receiver import _create_app
from integracao_bd_dominio.ingestion_delivery import IngestionDelivery
from integracao_bd_dominio.ingestion_state import IngestionState


def _required(name):
    value = os.environ.get(name, '')
    if not value:
        raise ValueError('Configuração do receptor ausente')
    return value


def _secret_file(path):
    path = Path(path)
    if not path.is_absolute():
        raise ValueError('Credencial inválida')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) & 0o077 or info.st_size > 8192):
            raise ValueError('Credencial inválida')
        data = os.read(fd, 8193)
        if len(data) != info.st_size:
            raise ValueError('Credencial inválida')
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError('Credencial inválida')
                result[key] = value
            return result
        return json.loads(data, object_pairs_hook=unique)
    finally:
        os.close(fd)


def create_app():
    if os.name != 'posix' or os.getuid() == 0 or _required('IBD_HTTPS_RECEIVER_ENABLED') != 'yes':
        raise RuntimeError('Receptor não habilitado')
    credentials = _secret_file(_required('IBD_HTTPS_CREDENTIAL_FILE'))
    if type(credentials) is not dict or set(credentials) != {'sender', 'key_id', 'secret_hex', 'companies'}:
        raise ValueError('Credencial inválida')
    secret_hex = credentials['secret_hex']
    companies = credentials['companies']
    if (type(secret_hex) is not str or not re.fullmatch(r'[0-9a-f]{64,2048}', secret_hex)
            or len(secret_hex) % 2 or type(companies) is not list or not companies
            or any(type(item) is not int or item < 0 for item in companies)
            or len(set(companies)) != len(companies)):
        raise ValueError('Credencial inválida')
    state_path = Path(_required('IBD_HTTPS_INGESTION_SQLITE'))
    if not state_path.is_absolute() or state_path.is_symlink() or state_path.parent.is_symlink():
        raise ValueError('Estado inválido')
    directory_info = state_path.parent.stat()
    file_info = state_path.stat()
    if (directory_info.st_uid != os.getuid() or stat.S_IMODE(directory_info.st_mode) & 0o077
            or file_info.st_uid != os.getuid() or not stat.S_ISREG(file_info.st_mode)
            or file_info.st_nlink != 1 or stat.S_IMODE(file_info.st_mode) & 0o077):
        raise ValueError('Estado inválido')
    raw_limit = os.environ.get('IBD_INGESTION_MAX_RECORDS', '100000')
    if not raw_limit.isascii() or not raw_limit.isdecimal() or not 1 <= int(raw_limit) <= 1000000:
        raise ValueError('Limite de ingestão inválido')
    state = IngestionState(state_path, max_nonces=int(raw_limit))
    # A inicialização é administrativa e explícita: nunca criar ou migrar aqui.
    with sqlite3.connect(state_path.as_uri() + '?mode=ro', uri=True) as db:
        if (db.execute('PRAGMA application_id').fetchone()[0] != 1229080649
                or db.execute('PRAGMA user_version').fetchone()[0] != 3
                or db.execute('PRAGMA quick_check').fetchone()[0] != 'ok'):
            raise ValueError('Estado inválido')
    state.is_published('00000000-0000-4000-8000-000000000000')
    inbox = Path(_required('IBD_HTTPS_INBOX'))
    if not inbox.is_absolute() or inbox.is_symlink() or not inbox.is_dir():
        raise ValueError('Inbox inválida')
    info = inbox.stat()
    if (stat.S_IMODE(info.st_mode) not in (0o3770, 0o3730) or info.st_uid == os.getuid()
            or info.st_gid not in (os.getegid(), *os.getgroups())):
        raise ValueError('Inbox inválida')
    raw_uid = _required('IBD_HTTPS_IMPORTER_UID')
    if not raw_uid.isascii() or not raw_uid.isdecimal() or int(raw_uid) <= 0:
        raise ValueError('Identidade inválida')
    if info.st_uid != int(raw_uid):
        raise ValueError('Identidade da inbox inválida')
    receipt = _required('IBD_HTTPS_RECEIPTS_DIR')
    fd = _directory(receipt, int(raw_uid), writer=False)
    os.close(fd)
    allow_v3 = snapshot_v3_enabled()
    delivery = IngestionDelivery(state, inbox, allow_v3=allow_v3, receipt_directory=receipt, importer_uid=int(raw_uid))
    return _create_app(credentials={(credentials['sender'], credentials['key_id']): (bytes.fromhex(secret_hex), companies)},
                       allow_v3=allow_v3, delivery=delivery)
