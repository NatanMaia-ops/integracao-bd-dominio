"""D2.15-E ZIP metadata worker; synthetic-only test route, no extraction."""

import json
import sys

from zip_metadata import inspect as inspect_metadata

MAX_FILE_BYTES = 2 * 1024 * 1024 * 1024


def inspect(path):
    return inspect_metadata(path, max_bytes=MAX_FILE_BYTES)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    try:
        result = inspect(args[1]) if len(args) == 2 and args[0] == '--supervised-worker' else {
            'signature_hex': None, 'classification': 'technical_error'}
    except Exception:
        result = {'signature_hex': None, 'classification': 'technical_error'}
    print(json.dumps(result, sort_keys=True))
    return 0 if result.get('classification') == 'zip_recognized' else 1


if __name__ == '__main__':
    raise SystemExit(main())
