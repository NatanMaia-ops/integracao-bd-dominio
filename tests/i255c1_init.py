import os, sqlite3
from pathlib import Path
for name,uid,gid,mode in [('panel',10002,10001,0o750),('identity',10001,10001,0o700),('ingestion',10003,10003,0o700),('inbox',10002,10003,0o3770),('custody',10002,10002,0o700),('receipts',10002,10003,0o2750),('receiver',10002,10002,0o700)]:
 p=Path('/source')/name; os.chown(p,uid,gid); os.chmod(p,mode)
for name in ('panel/painel.sqlite3','identity/identity.sqlite3','ingestion/state.sqlite3'):
 p=Path('/source')/name
 with sqlite3.connect(p) as db: db.execute('create table synthetic (id integer)'); db.execute('insert into synthetic values (1)')
 info=p.parent.stat(); os.chown(p,info.st_uid,info.st_gid); os.chmod(p,0o600)
Path('/source/receiver/incident.json').write_text('{"synthetic":true}')
os.chown('/source/receiver/incident.json',10002,10002); os.chmod('/source/receiver/incident.json',0o600)
print('SYNTHETIC_INIT=PASS')
