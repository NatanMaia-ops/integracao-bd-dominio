import io
import unittest
import zipfile
from unittest.mock import patch

import zip_metadata


class VirtualLargeFile(io.BytesIO):
    """Synthetic file reporting a large size without allocating its content."""

    def __init__(self):
        super().__init__(b'PK\x03\x04')
        self.bytes_read = 0
        self.virtual_end = False

    def read(self, size=-1):
        self.bytes_read += max(size, 0)
        if self.bytes_read > 4:
            raise AssertionError('unexpected content read')
        return super().read(size)

    def seek(self, offset, whence=0):
        if offset == 0 and whence == 2:
            self.virtual_end = True
            return 701 * 1024 * 1024
        return super().seek(offset, whence)

    def tell(self):
        if self.virtual_end:
            return 701 * 1024 * 1024
        return super().tell()


class LargeSyntheticTests(unittest.TestCase):
    def test_large_file_refused_before_zip_directory_or_members(self):
        source = VirtualLargeFile()
        with patch('pathlib.Path.open', return_value=source), \
             patch.object(zipfile, 'is_zipfile', side_effect=AssertionError('directory read')), \
             patch.object(zipfile.ZipFile, 'open', side_effect=AssertionError('member read')):
            result = zip_metadata.inspect('synthetic-large')
        self.assertEqual(result, {'signature_hex': '504b0304', 'classification': 'limit_exceeded'})
        self.assertEqual(source.bytes_read, 4)

    def test_100_entries_accepted_without_opening_members(self):
        class NonClosingBytesIO(io.BytesIO):
            def close(self):
                pass

        source = NonClosingBytesIO()
        with zipfile.ZipFile(source, 'w') as archive:
            for number in range(100):
                archive.writestr(str(number), b'')
        original = source.getvalue()
        source.seek(0)
        with patch('pathlib.Path.open', return_value=source), \
             patch.object(zipfile.ZipFile, 'open', side_effect=AssertionError('member read')):
            result = zip_metadata.inspect('synthetic')
            self.assertEqual(result['classification'], 'zip_recognized')
        self.assertEqual(source.getvalue(), original)


if __name__ == '__main__':
    unittest.main()
