import io
import json
import os
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch, Mock
import subprocess

import zip_bounded
import zip_supervised


def zip64_fixture():
    source = io.BytesIO()
    with zipfile.ZipFile(source, 'w') as archive:
        archive.writestr('synthetic', b'example')
    data = source.getvalue()
    end = data.rfind(b'PK\x05\x06')
    values = struct.unpack('<4s4H2LH', data[end:end + 22])
    _, _, _, count1, count2, central_size, central_offset, _ = values
    record = struct.pack('<4sQ2H2L4Q', b'PK\x06\x06', 44, 45, 45, 0, 0,
                         count1, count2, central_size, central_offset)
    locator = struct.pack('<4sLQL', b'PK\x06\x07', 0, end, 1)
    old = struct.pack('<4s4H2LH', b'PK\x05\x06', 0, 0, 0xffff, 0xffff,
                      0xffffffff, 0xffffffff, 0)
    return data[:end] + record + locator + old


class BoundedTests(unittest.TestCase):
    def test_zip_and_zip64_and_unchanged_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'fixture.zip'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('synthetic', b'content')
            normal = path.read_bytes()
            for content in (normal, zip64_fixture()):
                path.write_bytes(content)
                result = zip_bounded.inspect(path)
                self.assertEqual(result['classification'], 'zip_recognized')
                self.assertEqual(path.read_bytes(), content)

    def test_truncation_and_entry_limit(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'fixture.zip'
            path.write_bytes(zip64_fixture()[:-8])
            self.assertNotEqual(zip_bounded.inspect(path)['classification'], 'zip_recognized')
            with zipfile.ZipFile(path, 'w') as archive:
                for index in range(zip_bounded.MAX_ENTRIES + 1):
                    archive.writestr(str(index), b'')
            self.assertEqual(zip_bounded.inspect(path)['classification'], 'limit_exceeded')

    def test_missing_file_sanitized(self):
        self.assertEqual(zip_bounded.inspect('not-present')['classification'], 'read_error')

    def test_invalid_directory_offset_and_zip_comment_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'fixture.zip'
            data = bytearray(zip64_fixture())
            locator = data.rfind(b'PK\x06\x07')
            struct.pack_into('<Q', data, locator + 8, 0xffffffffffffffff)
            path.write_bytes(data)
            self.assertEqual(zip_bounded.inspect(path)['classification'], 'invalid_input')
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('synthetic', b'data')
                archive.comment = b'comment'
            self.assertEqual(zip_bounded.inspect(path)['classification'], 'invalid_input')

    def test_oversized_directory_is_rejected_before_parser(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'fixture.zip'
            size = zip_bounded.MAX_DIRECTORY + 1
            directory = b'PK\x01\x02' + bytes(size - 4)
            end = struct.pack('<4s4H2LH', b'PK\x05\x06', 0, 0, 1, 1, size, 0, 0)
            path.write_bytes(directory + end)
            with patch.object(zipfile, 'ZipFile', side_effect=AssertionError('parser called')):
                self.assertEqual(zip_bounded.inspect(path)['classification'], 'limit_exceeded')

    @unittest.skipUnless(os.name == 'posix', 'process group signals require POSIX')
    def test_supervisor_timeout_requests_group_termination(self):
        proc = Mock(pid=123, returncode=None)
        proc.communicate.side_effect = [subprocess.TimeoutExpired('synthetic', 5), (b'', b'')]
        with patch.object(zip_supervised.sys, 'platform', 'linux'), \
             patch.object(zip_supervised.subprocess, 'Popen', return_value=proc), \
             patch.object(zip_supervised.os, 'killpg', create=True) as kill:
            self.assertEqual(zip_supervised.supervise('synthetic')['classification'], 'timeout')
            kill.assert_called_once_with(123, zip_supervised.signal.SIGKILL)

    def test_supervisor_fails_closed_on_windows(self):
        with patch.object(zip_supervised.sys, 'platform', 'win32'):
            self.assertEqual(zip_supervised.supervise('synthetic')['classification'], 'unsupported_platform')

    @unittest.skipUnless(os.name == 'posix', 'resource limits require POSIX')
    def test_real_supervisor_timeout_and_memory_limit(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            supervisor = root / 'zip_supervised.py'
            source = Path(zip_supervised.__file__).read_text(encoding='utf-8')
            supervisor.write_text(source.replace('TIMEOUT_SECONDS = 5', 'TIMEOUT_SECONDS = 1'), encoding='utf-8')
            fake = root / 'zip_bounded.py'
            fake.write_text('import time\ndef inspect(path):\n    time.sleep(10)\n', encoding='utf-8')
            timeout = subprocess.run([os.sys.executable, '-B', str(supervisor), 'synthetic'],
                                     capture_output=True, text=True, timeout=8)
            self.assertEqual(json.loads(timeout.stdout)['classification'], 'timeout')
            fake.write_text(
                "def inspect(path):\n"
                "    try:\n        data = bytearray(256 * 1024 * 1024)\n"
                "    except MemoryError:\n        return {'classification':'limit_exceeded', 'signature_hex':None}\n"
                "    return {'classification':'invalid_input', 'signature_hex':None}\n", encoding='utf-8')
            memory = subprocess.run([os.sys.executable, '-B', str(supervisor), 'synthetic'],
                                    capture_output=True, text=True, timeout=8)
            self.assertEqual(json.loads(memory.stdout)['classification'], 'limit_exceeded')

    def test_no_read_of_member_content(self):
        source = io.BytesIO()
        with zipfile.ZipFile(source, 'w') as archive:
            archive.writestr('synthetic', b'private-data', compress_type=zipfile.ZIP_STORED)
        data = source.getvalue()
        start = 30 + len('synthetic')
        end = start + len(b'private-data')

        class Guarded(io.BytesIO):
            def read(self, count=-1):
                pos = self.tell()
                stop = len(data) if count < 0 else pos + count
                if pos < end and stop > start:
                    raise AssertionError('member content was read')
                return super().read(count)

        with patch('pathlib.Path.open', return_value=Guarded(data)):
            self.assertEqual(zip_bounded.inspect('synthetic')['classification'], 'zip_recognized')

    @unittest.skipUnless(os.name == 'posix', 'sparse fixture only on POSIX')
    def test_large_sparse_zip_and_supervised_execution(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'synthetic.zip'
            with path.open('wb') as output:
                output.seek(701 * 1024 * 1024)
                output.write(b'\x00')
            if path.stat().st_blocks * 512 > 16 * 1024 * 1024:
                self.skipTest('filesystem did not create a sparse file')
            with zipfile.ZipFile(path, 'a') as archive:
                archive.writestr('synthetic', b'data')
            before = path.stat().st_size
            result = zip_supervised.supervise(path)
            self.assertEqual(result['classification'], 'zip_recognized')
            self.assertEqual(path.stat().st_size, before)
            self.assertNotIn('synthetic', str(result))


if __name__ == '__main__':
    unittest.main()
