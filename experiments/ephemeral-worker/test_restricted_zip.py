import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import restricted_zip


class RestrictedZipTests(unittest.TestCase):
    def run_cli(self, path):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = restricted_zip.main([str(path)])
        self.assertEqual(err.getvalue(), '')
        result = json.loads(out.getvalue())
        self.assertEqual(set(result), {'signature_hex', 'classification', 'technical_status'})
        return code, result, out.getvalue()

    def test_valid_zip_read_only_and_no_metadata_leak(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'private-name.dom'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('secret-member.txt', 'synthetic')
            before = path.read_bytes()
            code, result, out = self.run_cli(path)
            self.assertEqual(code, 0)
            self.assertEqual(result, {'signature_hex': '504b0304', 'classification': 'zip_recognized', 'technical_status': 'ok'})
            self.assertNotIn('secret-member', out)
            self.assertNotIn(str(path), out)
            self.assertEqual(path.read_bytes(), before)

    def test_invalid_and_truncated(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'test.dom'
            path.write_bytes(b'not zip')
            for payload in (path.read_bytes(), b'PK\x03\x04broken'):
                path.write_bytes(payload)
                code, result, _ = self.run_cli(path)
                self.assertEqual(code, 1)
                self.assertEqual(result['classification'], 'zip_not_recognized')
                self.assertEqual(result['technical_status'], 'ok')
                self.assertEqual(path.read_bytes(), payload)

    def test_missing_and_read_failures_are_sanitized(self):
        code, result, output = self.run_cli('/does-not-exist/private.dom')
        self.assertEqual(code, 2)
        self.assertEqual(result, {'signature_hex': None, 'classification': 'read_error', 'technical_status': 'error'})
        self.assertNotIn('private', output)
        with patch.object(restricted_zip, 'inspect_file', side_effect=PermissionError('secret path')):
            code, result, output = self.run_cli('unused')
        self.assertEqual(code, 2)
        self.assertEqual(result['technical_status'], 'error')
        self.assertNotIn('secret', output)

    def test_unexpected_verifier_result_and_exception_fail_closed(self):
        for returned in ({'classification': 'other', 'first_four_bytes_hex': 'a' * 8},
                         {'classification': 'zip_structure_recognized', 'first_four_bytes_hex': 'secret'}):
            with patch.object(restricted_zip, 'inspect_file', return_value=returned):
                code, result, _ = self.run_cli('unused')
                self.assertEqual((code, result['technical_status']), (2, 'error'))
        with patch.object(restricted_zip, 'inspect_file', side_effect=RuntimeError('private')):
            code, _, output = self.run_cli('unused')
        self.assertEqual(code, 2)
        self.assertNotIn('private', output)

    def test_invalid_zip_structure_and_short_file_are_errors(self):
        with patch.object(restricted_zip, 'inspect_file', return_value={
            'classification': 'invalid_input', 'first_four_bytes_hex': '504b0304'
        }):
            code, result, _ = self.run_cli('unused')
        self.assertEqual(code, 3)
        self.assertEqual(result, {'signature_hex': '504b0304', 'classification': 'invalid_input', 'technical_status': 'error'})
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'short.dom'
            path.write_bytes(b'PK')
            code, result, _ = self.run_cli(path)
            self.assertEqual(code, 3)
            self.assertIsNone(result['signature_hex'])

    def test_process_missing_argument_has_only_sanitized_json(self):
        script = Path(restricted_zip.__file__).resolve()
        result = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 3)
        self.assertEqual(result.stderr, '')
        self.assertEqual(json.loads(result.stdout)['technical_status'], 'error')


if __name__ == '__main__':
    unittest.main()
