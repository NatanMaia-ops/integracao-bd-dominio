import subprocess
import sys
from pathlib import Path


def test_lock_excludes_another_process_and_releases(tmp_path):
    lock = tmp_path / 'cooperative.lock'
    code = "from scripts.i255c_lock import exclusive_lock; import sys; " \
           "p=exclusive_lock(sys.argv[1]); p.__enter__(); print('locked',flush=True); " \
           "sys.stdin.readline(); p.__exit__(None,None,None)"
    first = subprocess.Popen([sys.executable, '-c', code, str(lock)], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)
    try:
        assert first.stdout.readline().strip() == 'locked'
        other = subprocess.run([sys.executable, '-c', code, str(lock)], input='\n', capture_output=True, text=True)
        assert other.returncode != 0
        first.communicate('\n', timeout=10)
        assert first.returncode == 0
        after = subprocess.run([sys.executable, '-c', code, str(lock)], input='\n', capture_output=True, text=True)
        assert after.returncode == 0
        assert lock.exists()
    finally:
        if first.poll() is None:
            first.kill()
            first.wait()
