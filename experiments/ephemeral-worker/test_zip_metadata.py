import io
import json
import tempfile
import unittest
import zipfile
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import zip_metadata


class MetadataTests(unittest.TestCase):
    def test_valid_methods_and_encryption_flag_without_member_read(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'synthetic.dom'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('private-a', b'a', compress_type=zipfile.ZIP_STORED)
                archive.writestr('private-b', b'b', compress_type=zipfile.ZIP_DEFLATED)
            original = bytearray(path.read_bytes())
            position = original.find(b'PK\x01\x02')
            original[position + 8] |= 1
            path.write_bytes(original)
            with patch.object(zipfile.ZipFile, 'open', side_effect=AssertionError('member read')):
                result = zip_metadata.inspect(path)
            self.assertEqual(result['classification'], 'zip_recognized')
            self.assertEqual(result['compression_methods'], [0, 8])
            self.assertEqual(result['encryption_flag_present'], True)
            self.assertEqual(path.read_bytes(), original)
            self.assertNotIn('private', json.dumps(result))

    def test_invalid_truncated_short_and_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'fixture'
            self.assertEqual(zip_metadata.inspect(path)['classification'], 'read_error')
            for data, expected in ((b'bad data', 'zip_not_recognized'), (b'PK', 'invalid_input')):
                path.write_bytes(data)
                self.assertEqual(zip_metadata.inspect(path)['classification'], expected)
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('a', b'a')
            path.write_bytes(path.read_bytes()[:-12])
            self.assertNotEqual(zip_metadata.inspect(path)['classification'], 'zip_recognized')

    def test_limits_are_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'fixture'
            path.write_bytes(b'x' * (zip_metadata.MAX_BYTES + 1))
            self.assertEqual(zip_metadata.inspect(path)['classification'], 'limit_exceeded')
            with zipfile.ZipFile(path, 'w') as archive:
                for index in range(zip_metadata.MAX_ENTRIES + 1):
                    archive.writestr(str(index), b'')
            self.assertEqual(zip_metadata.inspect(path)['classification'], 'limit_exceeded')

    def test_read_error_is_sanitized(self):
        with patch('pathlib.Path.open', side_effect=PermissionError('secret path')):
            result = zip_metadata.inspect('unused')
        self.assertEqual(result['classification'], 'read_error')
        self.assertNotIn('secret', json.dumps(result))

    def test_cli_output_contains_no_private_paths_or_names(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'private-backup.dom'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('private-member.txt', b'data')
            result = subprocess.run([sys.executable, '-B', str(Path(zip_metadata.__file__)), str(path)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stderr, '')
            self.assertEqual(json.loads(result.stdout)['classification'], 'zip_recognized')
            self.assertNotIn('private', result.stdout)
            self.assertNotIn(temp, result.stdout)

    def test_malformed_central_directory_is_not_accepted(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'fixture'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('member', b'data')
            data = bytearray(path.read_bytes())
            offset = data.find(b'PK\x01\x02')
            data[offset:offset + 4] = b'BAD!'
            path.write_bytes(data)
            before = path.read_bytes()
            self.assertEqual(zip_metadata.inspect(path)['classification'], 'invalid_input')
            self.assertEqual(path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
