import importlib.util
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

spec = importlib.util.spec_from_file_location('helper', '/helper.py')
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)
with TemporaryDirectory() as tmp:
    root = Path(tmp); source = root / 'source'; backup = root / 'backup'; backup.mkdir(mode=0o700)
    for name in helper.COMPONENTS: (source / name).mkdir(parents=True)
    for name in helper.DATABASES:
        with sqlite3.connect(source / name) as db: db.execute('create table synthetic (id integer)')
    result = helper.capture(source, backup, 'one')
    assert (result / 'manifest.json').is_file()
    try: helper.capture(source, backup, 'one')
    except FileExistsError: pass
    else: raise AssertionError('Overwrite accepted')
    (source / helper.DATABASES[0]).unlink()
    try: helper.capture(source, backup, 'broken')
    except ValueError: pass
    else: raise AssertionError('Missing database accepted')
    assert not (backup / 'broken').exists()
    print('LINUX_CAPTURE_VALIDATION_COLLISION_FAILURE=PASS')
