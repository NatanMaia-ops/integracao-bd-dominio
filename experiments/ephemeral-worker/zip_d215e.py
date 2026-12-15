"""D2.15-E entry point: mandatory supervised, synthetic ZIP metadata inspection."""

import json
import os
import re
import sys

MEMORY_BYTES = 256 * 1024 * 1024
TIMEOUT_SECONDS = 15
MAX_STDOUT = 4096
MAX_CONCURRENT = 1


def _validate_child_output(output):
    failure = {'classification': 'technical_error', 'signature_hex': None}
    if type(output) is not bytes or len(output) > MAX_STDOUT:
        return failure
    try:
        parsed = json.loads(output)
        allowed = {'zip_recognized', 'zip_not_recognized', 'invalid_input',
                   'read_error', 'limit_exceeded', 'inconclusive'}
        if type(parsed) is not dict or parsed.get('classification') not in allowed:
            return failure
        classification = parsed['classification']
        expected_keys = ({'classification', 'signature_hex', 'compression_methods',
                          'encryption_flag_present', 'strong_encryption_flag_present'}
                         if classification == 'zip_recognized'
                         else {'classification', 'signature_hex'})
        if set(parsed) != expected_keys:
            return failure
        signature = parsed.get('signature_hex')
        if signature is not None and (type(signature) is not str or
                                      re.fullmatch('[0-9a-f]{8}', signature) is None):
            return failure
        result = {'classification': parsed['classification'], 'signature_hex': signature}
        if parsed['classification'] == 'zip_recognized':
            methods = parsed.get('compression_methods')
            encrypted = parsed.get('encryption_flag_present')
            strong = parsed.get('strong_encryption_flag_present')
            if (type(methods) is not list or len(methods) > 100 or
                    any(type(item) is not int or not 0 <= item <= 65535 for item in methods) or
                    type(encrypted) is not bool or type(strong) is not bool):
                return failure
            result.update(compression_methods=sorted(set(methods)),
                          encryption_flag_present=encrypted,
                          strong_encryption_flag_present=strong)
        return result
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
        return failure


def inspect(path):
    if os.name == 'nt':
        from zip_windows import inspect_metadata_synthetic
        return inspect_metadata_synthetic(path)
    if sys.platform == 'linux':
        from zip_supervised import supervise_metadata
        return supervise_metadata(path)
    return {'classification': 'unsupported_platform', 'signature_hex': None}


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        result = {'classification': 'invalid_input', 'signature_hex': None}
    else:
        try:
            result = inspect(args[0])
        except Exception:
            result = {'classification': 'technical_error', 'signature_hex': None}
    print(json.dumps(result, sort_keys=True))
    return 0 if result.get('classification') == 'zip_recognized' else 1


if __name__ == '__main__':
    raise SystemExit(main())
