"""Inspect ZIP metadata without extracting or reading archive members."""

import argparse
import json
import sys
import zipfile
from pathlib import Path


class ReadFailure(Exception):
    pass


class CheckedReader:
    def __init__(self, source):
        self.source = source

    def read(self, *args):
        try:
            return self.source.read(*args)
        except OSError as exc:
            raise ReadFailure from exc

    def seek(self, *args):
        try:
            return self.source.seek(*args)
        except OSError as exc:
            raise ReadFailure from exc

    def tell(self):
        try:
            return self.source.tell()
        except OSError as exc:
            raise ReadFailure from exc


def inspect_file(path):
    signature = None
    try:
        with Path(path).open('rb') as source:
            checked = CheckedReader(source)
            prefix = checked.read(4)
            if len(prefix) != 4:
                return {'classification': 'invalid_input', 'first_four_bytes_hex': None}
            signature = prefix.hex()
            checked.seek(0, 2)
            if checked.tell() < 22:
                return {'classification': 'zip_not_recognized', 'first_four_bytes_hex': signature}
            if not zipfile.is_zipfile(checked):
                return {'classification': 'zip_not_recognized', 'first_four_bytes_hex': signature}
            try:
                with zipfile.ZipFile(checked, mode='r') as archive:
                    entries = len(archive.infolist())
            except (zipfile.BadZipFile, ValueError):
                return {'classification': 'invalid_input', 'first_four_bytes_hex': signature}
        return {'classification': 'zip_recognized', 'first_four_bytes_hex': signature, 'entries': entries}
    except (OSError, ReadFailure):
        return {'classification': 'read_error', 'first_four_bytes_hex': signature}
    except (TypeError, ValueError):
        return {'classification': 'invalid_input', 'first_four_bytes_hex': signature}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', help='Path of a file explicitly authorized for inspection')
    args = parser.parse_args()
    try:
        result = inspect_file(args.path)
    except OSError:
        print('inspection_error', file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return {'zip_recognized': 0, 'zip_not_recognized': 1, 'read_error': 2, 'invalid_input': 3}[result['classification']]


if __name__ == '__main__':
    sys.exit(main())
