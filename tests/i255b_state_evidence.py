import hashlib, json, sqlite3
from pathlib import Path

result = {}
with sqlite3.connect('file:/ingestion/state.sqlite3?mode=ro', uri=True) as db:
    for table in ('deliveries','nonces','nonce_expirations','publication_intents','publication_confirmations'):
        rows = db.execute('select * from '+table+' order by 1,2').fetchall()
        result[table] = {'count': len(rows), 'sha256': hashlib.sha256(repr(rows).encode()).hexdigest()}
    result['ingestion_integrity'] = db.execute('pragma quick_check').fetchone()[0]
for name in ('custody','receipts','panel','receiver'):
    base=Path('/'+name)
    files=[]
    for p in sorted(base.rglob('*')):
        if p.is_file():
            files.append((str(p.relative_to(base)), hashlib.sha256(p.read_bytes()).hexdigest()))
    result[name]={'files': len(files), 'sha256': hashlib.sha256(repr(files).encode()).hexdigest()}
print(json.dumps(result, sort_keys=True))
