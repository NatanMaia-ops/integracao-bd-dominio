import hashlib,json,sqlite3
from pathlib import Path
pending='c40f73ef-1352-4d7e-bc32-74163e909a33'
new='9f7b2e85-5400-422c-81b0-79c738eee9fe'
with sqlite3.connect('file:/ingestion/state.sqlite3?mode=ro',uri=True) as db:
 assert db.execute('pragma quick_check').fetchone()==('ok',)
 assert db.execute('select state,attempt from publication_intents where snapshot_id=?',(pending,)).fetchone()==('committed','attempt-'+'7'*32)
 assert not db.execute('select 1 from publication_confirmations where snapshot_id=?',(pending,)).fetchone()
 assert not db.execute('select 1 from nonces where nonce=?',('5'*64,)).fetchone()
 assert db.execute('select 1 from nonces where nonce=?',('b'*64,)).fetchone()
 assert db.execute('select 1 from nonces where nonce=?',('c'*64,)).fetchone()
 delivery=db.execute('select snapshot_hash,manifest_hash from deliveries where snapshot_id=?',(new,)).fetchone()
 attempt=db.execute('select attempt from publication_intents where snapshot_id=?',(new,)).fetchone()[0]
 assert db.execute('select attempt from publication_confirmations where snapshot_id=?',(new,)).fetchone()==(attempt,)
 receipt=json.loads((Path('/receipts')/(attempt+'.json')).read_text())
 assert (receipt['snapshot_sha256'],receipt['manifest_sha256'])==delivery and receipt['snapshot_id']==new
 folder=Path('/custody')/attempt
 assert json.loads((folder/'imported.json').read_text())['snapshot_id']==new
 assert len(list(Path('/receipts').glob(attempt+'.json')))==1
 snap=folder/(new+'.snapshot.json'); manifest=Path(str(snap)+'.manifest.json')
 assert (hashlib.sha256(snap.read_bytes()).hexdigest(),hashlib.sha256(manifest.read_bytes()).hexdigest())==delivery
with sqlite3.connect('file:/panel/painel.sqlite3?mode=ro',uri=True) as db:
 assert db.execute('select sha256 from snapshot_integrity where snapshot_id=?',(new,)).fetchone()==(delivery[0],)
print('PENDING_NONCES_RECONCILIATION_RECEIPT_PANEL_INTEGRITY=PASS')
print('SNAPSHOT_SHA256='+delivery[0]+' MANIFEST_SHA256='+delivery[1])
