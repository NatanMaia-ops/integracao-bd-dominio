import sqlite3,time
from integracao_bd_dominio.ingestion_state import IngestionState
p='/ingestion/state.sqlite3'
s=IngestionState(p)
u='c40f73ef-1352-4d7e-bc32-74163e909a33'
s.reserve('synthetic','7'*64,u,'8'*64,'9'*64,request_timestamp=int(time.time()))
s.commit_publication(u,'attempt-'+'7'*32)
with sqlite3.connect(p) as db:
 db.execute('insert into nonces values (?,?)',('synthetic','6'*64))
 db.execute('insert into nonce_expirations values (?,?,?)',('synthetic','6'*64,int(time.time())-2000))
print('PENDING_AND_ELIGIBLE_PREPARED')
