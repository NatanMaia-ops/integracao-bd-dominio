"""Prepare only synthetic restored-volume names for the start-gate test."""
from pathlib import Path

root = Path(__file__).resolve().parents[1]
lines = (root / 'artifacts/i255c2-restored.env').read_text(encoding='utf-8').splitlines()
mapping = {
    'IBD_PANEL_VOLUME': 'panel', 'IBD_IDENTITY_VOLUME': 'identity',
    'IBD_INGESTION_VOLUME': 'ingestion', 'IBD_INBOX_VOLUME': 'inbox',
    'IBD_CUSTODY_VOLUME': 'custody', 'IBD_RECEIPTS_VOLUME': 'receipts',
    'IBD_RECEIVER_VOLUME': 'receiver',
}
prefix = 'ibd-restore-synthetic-neg-d-'
result = []
for line in lines:
    key = line.split('=', 1)[0] if '=' in line else ''
    if key in mapping:
        line = key + '=' + prefix + mapping[key]
    result.append(line)
(root / 'artifacts/i255c2-negative-restored.env').write_text('\n'.join(result) + '\n', encoding='utf-8')
print('SYNTHETIC_RESTORE_ENV_READY')
