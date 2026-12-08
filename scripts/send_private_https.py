"""Envia snapshot já produzido, sem conectar ao banco de origem."""
import argparse
import getpass
import importlib.util
import json
from pathlib import Path

from integracao_bd_dominio import https_client
from integracao_bd_dominio.config import executable_extraction_scope
from integracao_bd_dominio.https_client import (
    InvalidDeliveryConfigError,
    is_allowed_diagnostic_code,
)


def _load_private():
    spec = importlib.util.spec_from_file_location('ntfs_private_sqlite', Path(__file__).with_name('ntfs_private_sqlite.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def send_private(directory, identifier, *, operational_dirs, operator_sid, url, sender_id, key_id,
                 secret, companies, snapshot_version=1, fonte_aso=None, cafile=None):
    try:
        scope = executable_extraction_scope(companies)
    except ValueError:
        raise InvalidDeliveryConfigError('Escopo incompatível', code='escopo_ou_payload_incompativel') from None
    if type(snapshot_version) is not int or snapshot_version not in (1, 3):
        raise InvalidDeliveryConfigError('Versão privada não suportada', code='escopo_ou_payload_incompativel')
    if snapshot_version == 3:
        if fonte_aso not in ('monitoramento_saude', 'atestados_ocupacionais'):
            raise InvalidDeliveryConfigError('Fonte de ASO obrigatória', code='escopo_ou_payload_incompativel')
    elif fonte_aso is not None:
        raise InvalidDeliveryConfigError('Fonte incompatível', code='escopo_ou_payload_incompativel')
    try:
        payload = _load_private().capture_private_payload(
            directory, identifier, operator_sid=operator_sid,
            operational_dirs=operational_dirs, allow_v3=snapshot_version == 3,
        )
        data = json.loads(payload.snapshot)
    except ValueError:
        raise InvalidDeliveryConfigError('Payload privado incompatível', code='escopo_ou_payload_incompativel') from None
    if (data['version'] != snapshot_version or {c['codi_emp'] for c in data['companies']} != set(scope)
            or (snapshot_version == 3 and data['fonte_aso'] != fonte_aso)):
        raise InvalidDeliveryConfigError('Snapshot incompatível com autorização', code='escopo_ou_payload_incompativel')
    return https_client.send(payload, url=url, sender_id=sender_id, key_id=key_id, secret=secret,
                             allow_v3=snapshot_version == 3, cafile=cafile)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Enviar snapshot privado já produzido')
    parser.add_argument('--diretorio', required=True)
    parser.add_argument('--snapshot-id', required=True)
    parser.add_argument('--diretorio-operacional', action='append', required=True)
    parser.add_argument('--empresa', action='append', type=int, required=True)
    parser.add_argument('--versao', type=int, choices=(1, 3), default=1)
    parser.add_argument('--fonte-aso', choices=('monitoramento_saude', 'atestados_ocupacionais'))
    parser.add_argument('--url', required=True)
    parser.add_argument('--sender-id', required=True)
    parser.add_argument('--key-id', required=True)
    parser.add_argument('--ca-file')
    args = parser.parse_args(argv)
    try:
        private = _load_private()._load('ntfs_private_snapshot')
        sid = private._current_sid(*private._api())
        try:
            secret = bytes.fromhex(getpass.getpass('Chave HMAC hexadecimal: '))
        except ValueError:
            raise InvalidDeliveryConfigError('Credencial inválida', code='credencial_invalida') from None
        result = send_private(args.diretorio, args.snapshot_id, operational_dirs=args.diretorio_operacional,
                              operator_sid=sid, url=args.url, sender_id=args.sender_id, key_id=args.key_id,
                              secret=secret, companies=args.empresa, snapshot_version=args.versao,
                              fonte_aso=args.fonte_aso, cafile=args.ca_file)
    except Exception as exc:
        code = getattr(exc, 'code', None)
        if not is_allowed_diagnostic_code(code):
            code = 'erro_interno'
        raise SystemExit(
            f'Envio não confirmado (codigo={code}); preserve o estado para reconciliação.'
        ) from None
    print('Publicação confirmada na inbox; importação não confirmada.' if result == 'published'
          else 'Publicação já recebida; importação não confirmada.')


if __name__ == '__main__':
    main()
