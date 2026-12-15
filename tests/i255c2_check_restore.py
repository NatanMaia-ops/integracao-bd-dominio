"""Report only entry counts and restore markers for named mounted volumes."""
from pathlib import Path
import json
import sys

result = {}
for name, value in (arg.split('=', 1) for arg in sys.argv[1:]):
    root = Path(value)
    result[name] = {
        'exists': root.is_dir(),
        'entries': sum(1 for _ in root.rglob('*')) if root.is_dir() else -1,
        'validated': (root / 'RESTORE_VALIDATED').is_file(),
        'incomplete': (root / 'RESTORE_INCOMPLETE').is_file(),
        'sentinel': (root / 'SENTINEL').is_file(),
    }
print(json.dumps(result, sort_keys=True))
