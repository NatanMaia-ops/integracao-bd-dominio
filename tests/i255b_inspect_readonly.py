import hashlib,json,sqlite3
from pathlib import Path
with sqlite3.connect('file:/ingestion/state.sqlite3?mode=ro',uri=True) as db:
 for table in ('deliveries','publication_intents','publication_confirmations'):
  print(table,db.execute('select * from '+table).fetchall())
for root in ('/custody','/receipts','/receiver/control'):
 for p in sorted(Path(root).rglob('*.json')):
  if not p.name.endswith('.snapshot.json'):
   print(str(p), p.read_text()[:2500])
with sqlite3.connect('file:/panel/painel.sqlite3?mode=ro',uri=True) as db:
 print('panel_tables',db.execute("select name from sqlite_master where type='table'").fetchall())
 for n in ('snapshots','snapshot_integrity'):
  try: print(n,db.execute('select * from '+n).fetchall())
  except sqlite3.Error: pass
