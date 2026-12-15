import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import zip_d215e
import zip_metadata


def zip64_fixture(comment=b''):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as archive:
        archive.writestr('synthetic-member', b'synthetic-payload')
        archive.comment = comment
    data = stream.getvalue()
    end = data.rfind(b'PK\x05\x06')
    _, _, _, disk_count, count, central_size, central_offset, _ = struct.unpack(
        '<4s4H2LH', data[end:end + 22])
    record = struct.pack('<4sQ2H2L4Q', b'PK\x06\x06', 44, 45, 45, 0, 0,
                         disk_count, count, central_size, central_offset)
    locator = struct.pack('<4sLQL', b'PK\x06\x07', 0, end, 1)
    eocd = struct.pack('<4s4H2LH', b'PK\x05\x06', 0, 0, 0xffff, 0xffff,
                       0xffffffff, 0xffffffff, len(comment)) + comment
    return data[:end] + record + locator + eocd


def zip64_entry_fixture():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as archive:
        archive.writestr('x', b'y')
    data = bytearray(stream.getvalue())
    central = data.find(b'PK\x01\x02')
    end = data.rfind(b'PK\x05\x06')
    extra = struct.pack('<HHQQQ', 1, 24, 1, 1, 0)
    struct.pack_into('<L', data, central + 20, 0xffffffff)
    struct.pack_into('<L', data, central + 24, 0xffffffff)
    struct.pack_into('<H', data, central + 30, len(extra))
    struct.pack_into('<L', data, central + 42, 0xffffffff)
    name_length = struct.unpack_from('<H', data, central + 28)[0]
    data[central + 46 + name_length:central + 46 + name_length] = extra
    struct.pack_into('<L', data, end + len(extra) + 12, len(data[central:]) - 22)
    return bytes(data)


def sparse_large_zip(path, size=701 * 1024 * 1024):
    name = b'x'
    local = struct.pack('<4s5H3L2H', b'PK\x03\x04', 20, 0, 0, 0, 0, 0, size, size,
                        len(name), 0) + name
    central = struct.pack('<4s6H3L5H2L', b'PK\x01\x02', 20, 20, 0, 0, 0, 0,
                          0, size, size, len(name), 0, 0, 0, 0, 0, 0) + name
    directory_offset = len(local) + size
    end = struct.pack('<4s4H2LH', b'PK\x05\x06', 0, 0, 1, 1, len(central),
                      directory_offset, 0)
    with path.open('wb') as output:
        output.write(local)
        output.seek(directory_offset)
        output.write(central)
        output.write(end)


class D215ETests(unittest.TestCase):
    def test_cleanup_failure_is_not_reported_as_success(self):
        import zip_supervised
        from unittest.mock import Mock
        process = Mock(pid=123)
        process.poll.return_value = None
        with patch.object(zip_supervised.signal, 'SIGKILL', 9, create=True), \
             patch.object(zip_supervised.os, 'killpg', side_effect=OSError('private'), create=True):
            self.assertFalse(zip_supervised._cleanup_metadata_process(process, None))

    def test_cleanup_requires_reader_to_stop(self):
        import zip_supervised
        from unittest.mock import Mock
        process = Mock(pid=123)
        process.poll.return_value = 0
        reader = Mock(ident=1)
        reader.is_alive.return_value = True
        with patch.object(zip_supervised.signal, 'SIGKILL', 9, create=True), \
             patch.object(zip_supervised.os, 'killpg', side_effect=ProcessLookupError, create=True):
            self.assertFalse(zip_supervised._cleanup_metadata_process(process, reader))

    @unittest.skipUnless(sys.platform == 'linux', 'Linux supervisor required')
    def test_linux_public_result_fails_closed_if_cleanup_unconfirmed(self):
        import zip_supervised
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'synthetic.zip'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('synthetic', b'content')
            original_cleanup = zip_supervised._cleanup_metadata_process
            def unconfirmed(proc, reader):
                self.assertTrue(original_cleanup(proc, reader))
                return False
            with patch.object(zip_supervised, '_cleanup_metadata_process', side_effect=unconfirmed):
                result = zip_d215e.inspect(path)
            self.assertEqual(result, {'classification': 'technical_error', 'signature_hex': None})

    def test_direct_worker_cli_refuses_input_without_supervisor_marker(self):
        worker = Path(zip_d215e.__file__).with_name('zip_d215e_worker.py')
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'synthetic.zip'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('synthetic-member', b'content')
            proc = subprocess.run([sys.executable, '-B', str(worker), str(path)],
                                  capture_output=True, text=True, timeout=10)
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(json.loads(proc.stdout)['classification'], 'technical_error')
            self.assertEqual(proc.stderr, '')

    def test_metadata_reader_closes_pipe_on_success_and_overflow(self):
        import threading
        import zip_supervised
        for payload in (b'{}', b'x' * 8192):
            pipe = io.BytesIO(payload)
            zip_supervised._read_limited(pipe, bytearray(), threading.Event(), threading.Event())
            self.assertTrue(pipe.closed)

    def test_approved_resource_caps_are_configured(self):
        self.assertEqual(zip_d215e.MEMORY_BYTES, 256 * 1024 * 1024)
        self.assertEqual(zip_d215e.TIMEOUT_SECONDS, 15)
        self.assertEqual(zip_d215e.MAX_STDOUT, 4096)
        self.assertEqual(zip_metadata.MAX_ENTRIES, 100)
        self.assertEqual(zip_d215e.MAX_CONCURRENT, 1)

    def test_zip64_and_comment_report_only_allowlisted_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'private.zip'
            content = zip64_fixture(b'secret-comment')
            path.write_bytes(content)
            before = path.read_bytes()
            result = zip_d215e.inspect(path)
            self.assertEqual(result['classification'], 'zip_recognized')
            self.assertEqual(result['signature_hex'], '504b0304')
            self.assertEqual(result['compression_methods'], [0])
            self.assertEqual(set(result), {'classification', 'signature_hex',
                                           'compression_methods', 'encryption_flag_present',
                                           'strong_encryption_flag_present'})
            self.assertNotIn('secret', json.dumps(result))
            self.assertEqual(path.read_bytes(), before)

    def test_zip64_per_entry_extra_is_read_as_metadata_only(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'zip64-entry.zip'
            payload = zip64_entry_fixture()
            path.write_bytes(payload)
            before = path.read_bytes()
            with patch.object(zipfile.ZipFile, 'open', side_effect=AssertionError('member opened')):
                result = zip_d215e.inspect(path)
            self.assertEqual(result['classification'], 'zip_recognized')
            self.assertEqual(result['compression_methods'], [0])
            self.assertEqual(path.read_bytes(), before)

    def test_ambiguous_and_invalid_files_fail_closed_without_details(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'fixture'
            path.write_bytes(b'PK\x03\x04' + b'x' * 60)
            result = zip_d215e.inspect(path)
            self.assertIn(result['classification'], {'invalid_input', 'inconclusive'})
            self.assertEqual(set(result), {'classification', 'signature_hex'})
            self.assertNotIn(str(path), json.dumps(result))

    def test_metadata_reader_uses_library_and_never_opens_member(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'synthetic.zip'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('private-member', b'private-payload')
            before = path.read_bytes()
            with patch.object(zipfile.ZipFile, 'open', side_effect=AssertionError('member opened')):
                result = zip_metadata.inspect(path)
            self.assertEqual(result['classification'], 'zip_recognized')
            self.assertEqual(path.read_bytes(), before)

    def test_supervisor_stdout_allowlist_rejects_oversized_child_output(self):
        result = zip_d215e._validate_child_output(b'x' * (zip_d215e.MAX_STDOUT + 1))
        self.assertEqual(result, {'classification': 'technical_error', 'signature_hex': None})
        leak = json.dumps({'classification': 'invalid_input', 'signature_hex': None,
                           'member_name': 'private'}).encode()
        self.assertEqual(zip_d215e._validate_child_output(leak),
                         {'classification': 'technical_error', 'signature_hex': None})

    def test_worker_rejects_more_than_one_hundred_entries(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'many.zip'
            with zipfile.ZipFile(path, 'w') as archive:
                for index in range(101):
                    archive.writestr(str(index), b'')
            self.assertEqual(zip_metadata.inspect(path)['classification'], 'limit_exceeded')

    @unittest.skipUnless(sys.platform == 'linux', 'sparse large-file fixture is exercised on Linux')
    def test_supervised_sparse_zip_larger_than_700_mib(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'large-synthetic.zip'
            sparse_large_zip(path)
            stat_before = path.stat()
            if not hasattr(stat_before, 'st_blocks') or stat_before.st_blocks * 512 > 16 * 1024 * 1024:
                self.skipTest('sparse allocation unavailable or exceeds 16 MiB')
            self.assertGreater(stat_before.st_size, 700 * 1024 * 1024)
            before = stat_before.st_size
            with path.open('rb') as source:
                first = source.read(64)
                source.seek(-128, 2)
                last = source.read(128)
            print(f'\nD215F sparse_before logical={before} allocated={stat_before.st_blocks * 512}', flush=True)
            result = zip_d215e.inspect(path)
            self.assertEqual(result['classification'], 'zip_recognized')
            self.assertEqual(result['compression_methods'], [0])
            stat_after = path.stat()
            self.assertEqual(stat_after.st_size, before)
            self.assertEqual(stat_after.st_blocks, stat_before.st_blocks)
            self.assertEqual(stat_after.st_mtime_ns, stat_before.st_mtime_ns)
            with path.open('rb') as source:
                self.assertEqual(source.read(64), first)
                source.seek(-128, 2)
                self.assertEqual(source.read(128), last)
            print(f'D215F sparse_after logical={stat_after.st_size} allocated={stat_after.st_blocks * 512}', flush=True)

    @unittest.skipUnless(sys.platform == 'linux', 'process group controls require Linux')
    def test_linux_metadata_supervisor_enforces_timeout_memory_and_stdout(self):
        import zip_supervised
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            script = root / 'sleep.py'
            script.write_text('import time; time.sleep(30)')
            with patch.object(zip_supervised, '_metadata_child', return_value=[sys.executable, str(script)]):
                start = time.monotonic()
                result = zip_supervised.supervise_metadata('synthetic')
                self.assertLess(time.monotonic() - start, 20)
                self.assertEqual(result['classification'], 'timeout')
            marker = root / 'memory-result'
            program = (f'import pathlib\np=pathlib.Path({str(marker)!r})\n'
                       'try:\n bytearray(300*1024*1024)\nexcept MemoryError:\n p.write_text("limited")\n'
                       'else:\n p.write_text("allocated")')
            script.write_text(program)
            with patch.object(zip_supervised, '_metadata_child', return_value=[sys.executable, str(script)]):
                result = zip_supervised.supervise_metadata('synthetic')
                self.assertEqual(result['classification'], 'technical_error')
                self.assertEqual(marker.read_text(), 'limited')
            script.write_text('print("x" * 8192)')
            with patch.object(zip_supervised, '_metadata_child', return_value=[sys.executable, str(script)]):
                result = zip_supervised.supervise_metadata('synthetic')
                self.assertEqual(result['classification'], 'technical_error')

    @unittest.skipUnless(sys.platform == 'linux', 'process group controls require Linux')
    def test_linux_metadata_timeout_terminates_descendant(self):
        import zip_supervised
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            marker = root / 'descendant-marker'
            started = root / 'descendant-started'
            delayed = (f'import time,pathlib; pathlib.Path({str(started)!r}).write_text("started"); '
                       f'time.sleep(17); pathlib.Path({str(marker)!r}).write_text("created")')
            parent = ('import subprocess,sys,time; '
                      f'subprocess.Popen([sys.executable,"-c",{delayed!r}]); time.sleep(30)')
            real_killpg = os.killpg
            def _killpg_allowing_reap(pgid, sig):
                if sig == 0:
                    for _ in range(10):
                        real_killpg(pgid, 0)
                        time.sleep(0.05)
                return real_killpg(pgid, sig)
            with patch.object(zip_supervised, '_metadata_child', return_value=[sys.executable, '-c', parent]):
                with patch.object(zip_supervised.os, 'killpg', side_effect=_killpg_allowing_reap):
                    result = zip_supervised.supervise_metadata('synthetic')
            self.assertEqual(result['classification'], 'timeout')
            self.assertTrue(started.exists())
            time.sleep(3.2)
            self.assertFalse(marker.exists())

    @unittest.skipUnless(sys.platform == 'linux', 'Linux flock is used for concurrency control')
    def test_linux_supervisor_refuses_a_second_concurrent_inspection(self):
        import fcntl
        import zip_supervised
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'synthetic.zip'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('synthetic', b'data')
            with Path(zip_supervised.__file__).open('rb') as held_lock:
                fcntl.flock(held_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = zip_d215e.inspect(path)
            self.assertEqual(result['classification'], 'inconclusive')

    @unittest.skipUnless(sys.platform == 'linux', 'Linux flock is required')
    def test_linux_shared_lock_refuses_independent_copy(self):
        import importlib.util
        import shutil
        import zip_supervised
        with tempfile.TemporaryDirectory() as temp:
            duplicate = Path(temp) / 'zip_supervised.py'
            shutil.copy2(zip_supervised.__file__, duplicate)
            spec = importlib.util.spec_from_file_location('synthetic_copy_supervisor', duplicate)
            other = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(other)
            with zip_supervised._shared_lock():
                result = other.supervise_metadata('synthetic')
            self.assertEqual(result['classification'], 'inconclusive')

    @unittest.skipUnless(sys.platform == 'linux', 'Linux flock is required')
    def test_linux_two_processes_from_different_copies_share_lock(self):
        import select
        import shutil
        import zip_supervised
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            copy = root / 'zip_supervised.py'
            shutil.copy2(zip_supervised.__file__, copy)
            holder_code = ('import zip_supervised,sys; '
                           'lock=zip_supervised._shared_lock(); lock.__enter__(); '
                           'print("locked",flush=True); sys.stdin.read(1); lock.__exit__(None,None,None)')
            holder = subprocess.Popen([sys.executable, '-B', '-c', holder_code], cwd=root,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      text=True)
            try:
                self.assertTrue(select.select([holder.stdout], [], [], 10)[0], 'holder not ready')
                self.assertEqual(holder.stdout.readline().strip(), 'locked')
                entry = Path(zip_supervised.__file__).with_name('zip_d215e.py')
                denied = subprocess.run([sys.executable, '-B', str(entry), 'synthetic'],
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(json.loads(denied.stdout)['classification'], 'inconclusive')
                self.assertEqual(denied.stderr, '')
                holder.stdin.write('x')
                holder.stdin.flush()
                holder.wait(timeout=10)
                self.assertEqual(holder.returncode, 0)
                with zip_supervised._shared_lock():
                    pass
            finally:
                if holder.poll() is None:
                    holder.kill()
                    holder.wait(timeout=5)
                for pipe in (holder.stdin, holder.stdout, holder.stderr):
                    pipe.close()

    @unittest.skipUnless(sys.platform == 'linux', 'Linux process group signals are required')
    def test_linux_sigint_cleans_child_and_releases_shared_lock(self):
        import signal
        import zip_supervised
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            started = root / 'started'
            marker = root / 'late'
            program = (f'import pathlib,time; pathlib.Path({str(started)!r}).write_text("started"); '
                       f'time.sleep(4); pathlib.Path({str(marker)!r}).write_text("late")')
            runner = ('import zip_supervised,sys; '
                      f'zip_supervised._metadata_child=lambda path: [sys.executable,"-c",{program!r}]; '
                      'zip_supervised.supervise_metadata("synthetic")')
            proc = subprocess.Popen([sys.executable, '-B', '-c', runner],
                                    cwd=Path(zip_supervised.__file__).parent,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
            try:
                deadline = time.monotonic() + 10
                while not started.exists() and proc.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(started.exists())
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=10)
                time.sleep(4.2)
                self.assertFalse(marker.exists())
                with zip_supervised._shared_lock():
                    pass
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)

    @unittest.skipUnless(sys.platform == 'linux', 'Linux flock is required')
    def test_linux_start_failure_releases_shared_and_inode_locks(self):
        import fcntl
        import zip_supervised
        with patch.object(zip_supervised.subprocess, 'Popen', side_effect=OSError('private')):
            result = zip_supervised.supervise_metadata('synthetic')
        self.assertEqual(result['classification'], 'technical_error')
        self.assertNotIn('private', json.dumps(result))
        with zip_supervised._shared_lock(), Path(zip_supervised.__file__).open('rb') as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    @unittest.skipUnless(sys.platform == 'linux', 'process group controls require Linux')
    def test_linux_interruption_cleans_child_and_releases_lock(self):
        import zip_supervised
        with tempfile.TemporaryDirectory() as temp:
            marker = Path(temp) / 'marker'
            started = Path(temp) / 'started'
            program = (f'import pathlib,time; pathlib.Path({str(started)!r}).write_text("started"); '
                       f'time.sleep(3); pathlib.Path({str(marker)!r}).write_text("late")')
            real_sleep = time.sleep
            def interrupt(_):
                deadline = time.monotonic() + 5
                while not started.exists() and time.monotonic() < deadline:
                    real_sleep(0.01)
                raise KeyboardInterrupt
            with patch.object(zip_supervised, '_metadata_child', return_value=[sys.executable, '-c', program]), \
                 patch.object(zip_supervised, '_pause', side_effect=interrupt):
                with self.assertRaises(KeyboardInterrupt):
                    zip_supervised.supervise_metadata('synthetic')
            self.assertTrue(started.exists())
            real_sleep(3.2)
            self.assertFalse(marker.exists())
            with zip_supervised._shared_lock():
                pass

    @unittest.skipUnless(sys.platform == 'linux', 'process group controls require Linux')
    def test_linux_supervisor_ends_descendant_when_worker_exits(self):
        import zip_supervised
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            marker = root / 'unexpected-descendant-marker'
            delayed = f'import time,pathlib; time.sleep(2); pathlib.Path({str(marker)!r}).write_text("created")'
            parent = ('import subprocess,sys; '
                      f'subprocess.Popen([sys.executable,"-c",{delayed!r}])')
            real_killpg = os.killpg
            def _killpg_allowing_reap(pgid, sig):
                if sig == 0:
                    for _ in range(10):
                        real_killpg(pgid, 0)
                        time.sleep(0.05)
                return real_killpg(pgid, sig)
            with patch.object(zip_supervised, '_metadata_child', return_value=[sys.executable, '-c', parent]):
                with patch.object(zip_supervised.os, 'killpg', side_effect=_killpg_allowing_reap):
                    result = zip_supervised.supervise_metadata('synthetic')
            self.assertEqual(result['classification'], 'technical_error')
            time.sleep(2.2)
            self.assertFalse(marker.exists())


if __name__ == '__main__':
    unittest.main()
