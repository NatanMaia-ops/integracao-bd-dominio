from pathlib import Path
import tempfile, sqlite3
from i255c_capture_helper import COMPONENTS, capture, restore

with tempfile.TemporaryDirectory() as tmp:
 root=Path(tmp); src=root/'src'; backup=root/'backup'; backup.mkdir(mode=0o700)
 for n in COMPONENTS: (src/n).mkdir(parents=True)
 for n in ('panel/painel.sqlite3','identity/identity.sqlite3','ingestion/state.sqlite3'):
  with sqlite3.connect(src/n) as db: db.execute('create table item (id integer)')
 capture(src,backup,'first')
 dest={n:root/('dest-'+n) for n in COMPONENTS}
 for p in dest.values(): p.mkdir()
 restore(backup,'first',dest)
 recapture=root/'recapture'; recapture.mkdir()
 for n,p in dest.items(): (recapture/n).symlink_to(p, target_is_directory=True)
 # Copy source directory paths by mapping actual restored trees, avoiding symlinks in capture roots.
 second=root/'second'; second.mkdir()
 import shutil
 for n,p in dest.items(): shutil.copytree(p,second/n)
 capture(second,backup,'second')
 print('RECAPTURE_AFTER_RESTORE=PASS')
