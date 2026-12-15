"""Inspect synthetic ZIP metadata only; never extract or read members."""

import json
import struct
import sys
import zipfile
from pathlib import Path

from inspect_zip import CheckedReader, ReadFailure

MAX_BYTES = 1024 * 1024
MAX_FILE_BYTES = 2 * 1024 * 1024 * 1024
MAX_ENTRIES = 100


def inspect(path, *, max_bytes=MAX_BYTES):
    result = {'signature_hex': None, 'classification': 'read_error'}
    try:
        with Path(path).open('rb') as source:
            checked = CheckedReader(source)
            prefix = checked.read(4)
            if len(prefix) != 4:
                return {'signature_hex': None, 'classification': 'invalid_input'}
            result['signature_hex'] = prefix.hex()
            checked.seek(0, 2)
            size = checked.tell()
            if size > max_bytes:
                result['classification'] = 'limit_exceeded'
            elif size < 22:
                result['classification'] = 'zip_not_recognized'
            else:
                try:
                    with zipfile.ZipFile(checked, 'r') as archive:
                        info = archive.infolist()
                        if len(info) > MAX_ENTRIES:
                            result['classification'] = 'limit_exceeded'
                        else:
                            result.update(classification='zip_recognized',
                                          compression_methods=sorted({entry.compress_type for entry in info}),
                                          encryption_flag_present=any(entry.flag_bits & 1 for entry in info),
                                          strong_encryption_flag_present=any(entry.flag_bits & 0x40 for entry in info))
                except (zipfile.BadZipFile, ValueError, struct.error):
                    result['classification'] = 'invalid_input'
                except (NotImplementedError, RuntimeError):
                    result['classification'] = 'inconclusive'
    except (OSError, ReadFailure):
        result['classification'] = 'read_error'
    except (ValueError, TypeError):
        result['classification'] = 'invalid_input'
    return result


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    try:
        result = inspect(args[0]) if len(args) == 1 else {'signature_hex': None, 'classification': 'invalid_input'}
    except Exception:
        result = {'signature_hex': None, 'classification': 'technical_error'}
    print(json.dumps(result, sort_keys=True))
    return 0 if result['classification'] == 'zip_recognized' else 1


if __name__ == '__main__':
    sys.exit(main())
