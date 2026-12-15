import json
import os
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import zip_windows


@unittest.skipUnless(os.name == 'nt', 'Windows Job Object only')
class WindowsSupervisorTests(unittest.TestCase):
    def test_d215h_same_process_concurrent_inspection_is_rejected(self):
        with zip_windows._inspection_lock:
            result = zip_windows.inspect_metadata_synthetic('synthetic')
        self.assertEqual(result['classification'], 'inconclusive')

    def test_d215h_other_process_in_same_session_is_rejected(self):
        import subprocess
        entry = Path(zip_windows.__file__).with_name('zip_d215e.py')
        with zip_windows._named_mutex():
            proc = subprocess.run([sys.executable, '-B', str(entry), 'synthetic'],
                                  capture_output=True, text=True, timeout=10)
        self.assertEqual(json.loads(proc.stdout)['classification'], 'inconclusive')
        self.assertEqual(proc.stderr, '')

    def test_d215h_copy_in_same_session_shares_mutex(self):
        import shutil
        import subprocess
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            lab = root / 'experiments' / 'ephemeral-worker'
            lab.mkdir(parents=True)
            scripts = root / 'scripts'
            scripts.mkdir()
            for name in ('zip_d215e.py', 'zip_windows.py'):
                shutil.copy2(Path(zip_windows.__file__).with_name(name), lab / name)
            shutil.copy2(zip_windows._path, scripts / zip_windows._path.name)
            with zip_windows._named_mutex():
                proc = subprocess.run([sys.executable, '-B', str(lab / 'zip_d215e.py'), 'synthetic'],
                                      capture_output=True, text=True, timeout=10)
            self.assertEqual(json.loads(proc.stdout)['classification'], 'inconclusive')
            self.assertEqual(proc.stderr, '')

    def test_d215h_sensitive_stderr_never_appears_in_result(self):
        command = [sys.executable, '-c', 'import sys; sys.stderr.write("private-secret"); print("ok")']
        result = zip_windows._metadata_output_only(command, 5)
        self.assertEqual(result['motivo'], 'concluido')
        self.assertTrue(result['limpeza_confirmada'])
        self.assertNotIn(b'private-secret', result['output'])
        self.assertNotIn('private-secret', str(result))

    def test_d215h_oversized_stderr_fails_and_releases_lock(self):
        command = [sys.executable, '-c', 'import sys; sys.stderr.write("x"*8192)']
        outcome = zip_windows._metadata_output_only(command, 5)
        self.assertNotEqual(outcome['motivo'], 'concluido')
        self.assertTrue(outcome['limpeza_confirmada'])
        self.assertNotIn('output', outcome)
        again = zip_windows._metadata_output_only([sys.executable, '-c', 'print(1)'], 5)
        self.assertEqual(again['motivo'], 'concluido')

    def test_d215h_interruption_confirms_cleanup_and_unlocks(self):
        command = [sys.executable, '-c', 'import time; time.sleep(10)']
        with patch.object(zip_windows, '_exchange_without_stderr_buffer', side_effect=KeyboardInterrupt):
            result = zip_windows._metadata_output_only(command, 5)
        self.assertEqual(result['motivo'], 'cancelado')
        self.assertTrue(result['limpeza_confirmada'])
        self.assertNotIn('output', result)
        again = zip_windows._metadata_output_only([sys.executable, '-c', 'print(1)'], 5)
        self.assertEqual(again['motivo'], 'concluido')

    def test_synthetic_zip_and_no_output_leak(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'private-fixture.zip'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('private-member', b'synthetic')
            result = zip_windows.inspect_synthetic(path)
            self.assertEqual(result['classification'], 'zip_recognized')
            self.assertNotIn('private', json.dumps(result))

    def test_association_failure_never_resumes(self):
        calls = []
        class FailingJob(zip_windows.WindowsJob):
            def assign(self, process):
                calls.append('assign')
                raise RuntimeError('synthetic')
        result = zip_windows.run_synthetic([sys.executable, '-c', 'print(1)'], timeout=2,
                                           job_factory=FailingJob, resume=lambda process: calls.append('resume'))
        self.assertNotIn('resume', calls)
        self.assertNotEqual(result['motivo'], 'concluido')
        self.assertTrue(result['limpeza_confirmada'])

    def test_assignment_precedes_resume(self):
        calls = []
        class RecordingJob(zip_windows.WindowsJob):
            def assign(self, process):
                super().assign(process)
                calls.append('assigned')
        def resume(process):
            calls.append('resume')
            zip_windows._job._resume_primary_thread(process)
        result = zip_windows.run_synthetic([sys.executable, '-c', 'print(1)'], timeout=3,
                                           job_factory=RecordingJob, resume=resume)
        self.assertEqual(result['motivo'], 'concluido')
        self.assertEqual(calls, ['assigned', 'resume'])

    def test_timeout_and_external_process_survives(self):
        import subprocess
        external = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'],
                                    creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            command = [sys.executable, '-c', 'import time; time.sleep(10)']
            result = zip_windows.run_synthetic(command, timeout=1)
            self.assertEqual(result['motivo'], 'timeout')
            self.assertTrue(result['limpeza_confirmada'])
            self.assertIsNone(external.poll())
        finally:
            external.terminate()
            external.wait(timeout=5)

    def test_job_memory_limit_prevents_large_allocation(self):
        program = ("try:\n data=bytearray(256*1024*1024)\n"
                   "except MemoryError:\n print('memory_limit')\n"
                   "else:\n print('unexpected_success')\n")
        result = zip_windows.run_synthetic([sys.executable, '-c', program], timeout=5)
        self.assertEqual(result['motivo'], 'concluido')
        self.assertTrue(result['limpeza_confirmada'])
        self.assertEqual(result['output'].strip(), b'memory_limit')

    def test_timeout_ends_descendant_before_it_can_write(self):
        with tempfile.TemporaryDirectory() as temp:
            marker = str(Path(temp) / 'synthetic-marker')
            child = f'import time,pathlib; time.sleep(3); pathlib.Path({marker!r}).write_text("created")'
            parent = ('import subprocess,sys,time; '
                      f'subprocess.Popen([sys.executable,"-c",{child!r}]); '
                      'time.sleep(10)')
            result = zip_windows.run_synthetic([sys.executable, '-c', parent], timeout=1)
            self.assertEqual(result['motivo'], 'timeout')
            self.assertTrue(result['limpeza_confirmada'])
            self.assertGreaterEqual(result['total_processos'], 2)
            time.sleep(3.2)
            self.assertFalse(Path(marker).exists())

    def test_d215e_stdout_cap_is_enforced_by_job_supervisor(self):
        outcome = zip_windows._metadata_output_only(
            [sys.executable, '-c', 'import sys; sys.stdout.write("x" * 8192)'], 5)
        self.assertNotEqual(outcome['motivo'], 'concluido')
        self.assertTrue(outcome['limpeza_confirmada'])

    def test_d215e_timeout_uses_supervised_job_and_cleans_descendant(self):
        with tempfile.TemporaryDirectory() as temp:
            marker = str(Path(temp) / 'd215e-descendant-marker')
            delayed = f'import time,pathlib; time.sleep(2); pathlib.Path({marker!r}).write_text("created")'
            parent = ('import subprocess,sys,time; '
                      f'subprocess.Popen([sys.executable,"-c",{delayed!r}]); time.sleep(10)')
            outcome = zip_windows._metadata_output_only([sys.executable, '-c', parent], 1)
            self.assertEqual(outcome['motivo'], 'timeout')
            self.assertTrue(outcome['limpeza_confirmada'])
            time.sleep(2.2)
            self.assertFalse(Path(marker).exists())


if __name__ == '__main__':
    unittest.main()
