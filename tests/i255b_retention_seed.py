import sqlite3,time
p='/ingestion/state.sqlite3'
with sqlite3.connect(p) as db:
    for digit, expiry in [('a',int(time.time())-2000),('b',int(time.time())+2000),('c',None)]:
        nonce=digit*64
        db.execute('insert into nonces(sender, nonce) values (?,?)', ('synthetic',nonce))
        if expiry is not None:
            db.execute('insert into nonce_expirations(sender,nonce,expires) values (?,?,?)', ('synthetic',nonce,expiry))
    print('PREPARED expired=1 future=1 legacy=1')
