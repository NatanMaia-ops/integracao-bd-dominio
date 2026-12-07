import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import inspect_zip
import restricted_zip


class ZipStateTests(unittest.TestCase):
    def test_four_states_and_original_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'synthetic.dom'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('private.txt', b'synthetic')
            good = path.read_bytes()
            cases = [(good, 'zip_recognized'), (b'not zip', 'zip_not_recognized'),
                     (good[:-12], 'zip_not_recognized'), (b'PK', 'invalid_input')]
            for content, expected in cases:
                path.write_bytes(content)
                with self.subTest(expected=expected):
                    self.assertEqual(inspect_zip.inspect_file(path)['classification'], expected)
                    self.assertEqual(path.read_bytes(), content)

    def test_read_error_not_swallowed_by_zipfile(self):
        class Broken(io.BytesIO):
            def seek(self, *args):
                raise OSError('private path')
        with patch('pathlib.Path.open', return_value=Broken(b'PK\x03\x04')):
            self.assertEqual(inspect_zip.inspect_file('synthetic')['classification'], 'read_error')

    def test_restricted_output_four_states(self):
        for classification in ('zip_recognized', 'zip_not_recognized', 'read_error', 'invalid_input'):
            result = {'classification': classification, 'first_four_bytes_hex': '504b0304', 'entries': 99}
            stream = io.StringIO()
            with self.subTest(classification=classification), patch.object(restricted_zip, 'inspect_file', return_value=result), patch('sys.stdout', stream):
                restricted_zip.main(['synthetic'])
            output = json.loads(stream.getvalue())
            self.assertEqual(output['classification'], classification)
            self.assertEqual(set(output), {'signature_hex', 'classification', 'technical_status'})
            self.assertNotIn('entries', stream.getvalue())


if __name__ == '__main__':
    unittest.main()
