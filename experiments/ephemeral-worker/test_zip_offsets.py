import io
import struct
import unittest
import zipfile
from unittest.mock import patch

import zip_bounded


class OffsetTests(unittest.TestCase):
    def fixture(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr('synthetic', b'content')
        return bytearray(stream.getvalue())

    def inspect_bytes(self, payload):
        with patch('pathlib.Path.open', return_value=io.BytesIO(payload)):
            return zip_bounded.inspect('synthetic')

    def test_local_offset_inside_central_directory_rejected(self):
        data = self.fixture()
        central = data.find(b'PK\x01\x02')
        struct.pack_into('<L', data, central + 42, central)
        self.assertEqual(self.inspect_bytes(data)['classification'], 'invalid_input')

    def test_declared_data_range_overlaps_directory_rejected(self):
        data = self.fixture()
        central = data.find(b'PK\x01\x02')
        struct.pack_into('<L', data, central + 20, central)
        self.assertEqual(self.inspect_bytes(data)['classification'], 'invalid_input')

    def test_unresolved_zip64_entry_offset_rejected(self):
        data = self.fixture()
        central = data.find(b'PK\x01\x02')
        struct.pack_into('<L', data, central + 42, 0xffffffff)
        self.assertEqual(self.inspect_bytes(data)['classification'], 'invalid_input')

    def test_two_entries_with_same_local_offset_are_rejected(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr('a', b'first')
            archive.writestr('b', b'second')
        data = bytearray(stream.getvalue())
        first = data.find(b'PK\x01\x02')
        second = data.find(b'PK\x01\x02', first + 4)
        first_offset = struct.unpack_from('<L', data, first + 42)[0]
        struct.pack_into('<L', data, second + 42, first_offset)
        self.assertEqual(self.inspect_bytes(data)['classification'], 'invalid_input')

    def test_out_of_bounds_directory_offset_rejected(self):
        data = self.fixture()
        end = data.rfind(b'PK\x05\x06')
        struct.pack_into('<L', data, end + 16, len(data) + 10)
        self.assertEqual(self.inspect_bytes(data)['classification'], 'invalid_input')


if __name__ == '__main__':
    unittest.main()
