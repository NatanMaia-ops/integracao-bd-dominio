"""Emit only a sanitized ZIP recognition result."""

import json
import re
import sys

from inspect_zip import inspect_file


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    result = {'signature_hex': None, 'classification': None, 'technical_status': 'error'}
    code = 2
    try:
        if len(args) != 1:
            result['classification'] = 'invalid_input'
            print(json.dumps(result, sort_keys=True))
            return 3
        inspected = inspect_file(args[0])
        signature = inspected['first_four_bytes_hex']
        classification = inspected['classification']
        if signature is not None and (not isinstance(signature, str) or not re.fullmatch(r'[0-9a-f]{8}', signature)):
            raise ValueError('invalid signature')
        codes = {'zip_recognized': 0, 'zip_not_recognized': 1, 'read_error': 2, 'invalid_input': 3}
        if classification not in codes or (classification in ('zip_recognized', 'zip_not_recognized') and signature is None):
            raise ValueError('invalid classification')
        code = codes[classification]
        result = {'signature_hex': signature, 'classification': classification,
                  'technical_status': 'ok' if code < 2 else 'error'}
    except Exception:
        pass
    print(json.dumps(result, sort_keys=True))
    return code


if __name__ == '__main__':
    sys.exit(main())
