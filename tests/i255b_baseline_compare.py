import hashlib,json,sqlite3
from pathlib import Path
base=json.loads(Path('/baseline.json').read_text(encoding='utf-16'))
identifier='e6968de0-1904-4887-b4de-2d25f555d307'
with sqlite3.connect('file:/ingestion/state.sqlite3?mode=ro',uri=True) as db:
 for table in ('deliveries','publication_intents','publication_confirmations'):
  rows=db.execute('select * from '+table+' where snapshot_id=? order by 1,2',(identifier,)).fetchall()
  assert len(rows)==1 and hashlib.sha256(repr(rows).encode()).hexdigest()==base[table]['sha256'],table
for name,parts in [('custody',('attempt-e087aa78e5bc43aebbd29461b0120dea',)),('receipts',('attempt-e087aa78e5bc43aebbd29461b0120dea.json',))]:
 root=Path('/'+name); files=[]
 for p in sorted(root.rglob('*')):
  if p.is_file() and p.relative_to(root).parts[0] in parts: files.append((str(p.relative_to(root)),hashlib.sha256(p.read_bytes()).hexdigest()))
 assert len(files)==base[name]['files'] and hashlib.sha256(repr(files).encode()).hexdigest()==base[name]['sha256'],name
print('ORIGINAL_DELIVERY_INTENT_CONFIRMATION_CUSTODY_RECEIPT_HASHES=PASS')

