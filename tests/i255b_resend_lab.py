from pathlib import Path
from integracao_bd_dominio import https_client, sftp_payload

def main():
    folder = next(Path('/custody').glob('attempt-*'))
    snapshot = next(folder.glob('*.snapshot.json'))
    manifest = Path(str(snapshot) + '.manifest.json')
    identifier = snapshot.name.removesuffix('.snapshot.json')
    payload = sftp_payload.validate_payload(snapshot.read_bytes(), manifest.read_bytes(), identifier, allow_v3=True)
    result = https_client.send(payload, url='https://i255-proxy:8443/ingest', sender_id='synthetic', key_id='key', secret=b'x' * 32, allow_v3=True, cafile='/tls/cert.pem')
    assert result == 'duplicate'
    print('SYNTHETIC_HTTPS_DUPLICATE=PASS')

if __name__ == '__main__':
    main()
