import hashlib, json, sys
from pathlib import Path
from datetime import UTC, datetime
from uuid import uuid4
from integracao_bd_dominio import sftp_payload, https_client


def main():
    mode = sys.argv[1]
    folder = Path('/payload')
    if mode == 'create':
        source = next(Path('/custody').glob('attempt-*/*.snapshot.json'))
        value = json.loads(source.read_bytes())
        value['snapshot_id'] = str(uuid4())
        value['generated_at'] = datetime.now(UTC).isoformat()
        payload = sftp_payload.from_private_snapshot(value, allow_v3=True)
        (folder / 'snapshot').write_bytes(payload.snapshot)
        (folder / 'manifest').write_bytes(payload.manifest)
        (folder / 'id').write_text(payload.snapshot_id, encoding='ascii')
    else:
        payload = sftp_payload.validate_payload((folder / 'snapshot').read_bytes(), (folder / 'manifest').read_bytes(), (folder / 'id').read_text(encoding='ascii'), allow_v3=True)
    evidence = {'uuid': payload.snapshot_id, 'snapshot_sha256': hashlib.sha256(payload.snapshot).hexdigest(), 'manifest_sha256': hashlib.sha256(payload.manifest).hexdigest()}
    if mode != 'create':
        try:
            evidence['result'] = https_client.send(payload, url='https://i255-proxy:8443/ingest', sender_id='synthetic', key_id='key', secret=b'x'*32, allow_v3=True, cafile='/tls/cert.pem', global_timeout=10, timeout=5)
        except https_client.DeliveryError:
            evidence['result'] = 'unconfirmed'
        expected = {'outage':'unconfirmed','publish':'published','duplicate':'duplicate'}[mode]
        if evidence['result'] != expected:
            print('ATTEMPT=' + json.dumps(evidence, sort_keys=True), flush=True)
            raise RuntimeError('unexpected delivery result')
    print('ATTEMPT=' + json.dumps(evidence, sort_keys=True), flush=True)

if __name__ == '__main__': main()
