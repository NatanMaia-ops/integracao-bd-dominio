import contextlib
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from inspect_zip import inspect_file


class InspectZipTests(unittest.TestCase):
    def test_valid_zip_and_dom_extension_are_read_only(self):
        with tempfile.TemporaryDirectory() as temp:
            for name in ('archive.zip', 'backup.dom'):
                path = Path(temp) / name
                with zipfile.ZipFile(path, 'w') as archive:
                    archive.writestr('synthetic.txt', b'synthetic')
                before = path.read_bytes()
                result = inspect_file(path)
                self.assertEqual(result['classification'], 'zip_recognized')
                self.assertEqual(result['entries'], 1)
                self.assertEqual(path.read_bytes(), before)

    def test_invalid_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'invalid.dom'
            path.write_bytes(b'not zip')
            self.assertEqual(inspect_file(path)['classification'], 'zip_not_recognized')

    def test_truncated_file_does_not_pass(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'broken.dom'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('x', b'data')
            path.write_bytes(path.read_bytes()[:-12])
            self.assertNotEqual(inspect_file(path)['classification'], 'zip_recognized')

    def test_missing_file_raises(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(inspect_file(Path(temp) / 'missing.dom')['classification'], 'read_error')


if __name__ == '__main__':
    unittest.main()
