"""Create independent disposable copies of a synthetic backup in Docker volumes."""
import shutil
from pathlib import Path

source = Path('/backup/functional02')
if not source.is_dir():
    raise SystemExit('functional02 missing')
for name in ('tampered', 'incomplete', 'fault'):
    destination = Path('/copies') / name / 'functional02'
    if destination.exists():
        raise SystemExit('copy destination is not empty')
    shutil.copytree(source, destination, copy_function=shutil.copy2)
print('DISPOSABLE_COPIES_CREATED=3')
