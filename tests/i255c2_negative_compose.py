"""Resolve the seven functional source volumes for isolated negative tests."""
import json
from pathlib import Path

root = Path(__file__).resolve().parents[1]
base = json.loads((root / 'artifacts/i255c1-compose.json').read_text(encoding='utf-8'))
environment = {}
for line in (root / 'artifacts/i255b-final.env').read_text(encoding='utf-8').splitlines():
    if '=' in line:
        key, value = line.split('=', 1)
        environment[key] = value
names = {
    'panel': 'IBD_PANEL_VOLUME', 'identity': 'IBD_IDENTITY_VOLUME',
    'ingestion': 'IBD_INGESTION_VOLUME', 'inbox': 'IBD_INBOX_VOLUME',
    'custody': 'IBD_CUSTODY_VOLUME', 'receipts': 'IBD_RECEIPTS_VOLUME',
    'receiver': 'IBD_RECEIVER_VOLUME',
}
for logical, variable in names.items():
    base['volumes'][logical]['name'] = environment[variable]
(root / 'artifacts/i255c2-negative-compose.json').write_text(
    json.dumps(base, sort_keys=True, indent=2) + '\n', encoding='utf-8'
)
(root / 'artifacts/i255c2-negative.env').write_text('', encoding='ascii')
print('SOURCE_VOLUMES=' + json.dumps({key: base['volumes'][key]['name'] for key in names}, sort_keys=True))
