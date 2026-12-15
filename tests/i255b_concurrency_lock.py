import sqlite3,time
from pathlib import Path
p=Path('/signal')
with sqlite3.connect('/ingestion/state.sqlite3',isolation_level=None) as db:
 db.execute('BEGIN IMMEDIATE')
 (p/'locked').write_text(str(time.monotonic()))
 until=time.monotonic()+20
 while not (p/'release').exists() and time.monotonic()<until: time.sleep(.02)
 assert (p/'release').exists()
 db.execute('COMMIT')
 (p/'unlocked').write_text(str(time.monotonic()))
