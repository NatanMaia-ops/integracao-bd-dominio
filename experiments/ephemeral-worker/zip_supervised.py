"""Run synthetic ZIP inspection with Linux process limits; fail closed elsewhere."""

import json
import contextlib
import os
import re
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

MEMORY_BYTES = 128 * 1024 * 1024
TIMEOUT_SECONDS = 5
METADATA_MEMORY_BYTES = 256 * 1024 * 1024
METADATA_TIMEOUT_SECONDS = 15
METADATA_MAX_STDOUT = 4096


def _pause(seconds):
    time.sleep(seconds)


@contextlib.contextmanager
def _shared_lock():
    """Cooperative lock for one UID in the same /tmp mount namespace."""
    import fcntl
    flags = os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW
    fd = os.open('/tmp/ibd-d215h-uid-' + str(os.getuid()) + '.lock', flags, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                info.st_nlink != 1 or stat.S_IMODE(info.st_mode) & 0o077):
            raise OSError('invalid lock')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _metadata_child(path):
    script = Path(__file__).with_name('zip_d215e_worker.py').resolve()
    return [sys.executable, '-B', str(script), '--supervised-worker', str(path)]


def _read_limited(pipe, output, overflow, failed):
    try:
        while True:
            chunk = pipe.read(512)
            if not chunk:
                return
            if len(output) + len(chunk) > METADATA_MAX_STDOUT:
                overflow.set()
                return
            output.extend(chunk)
    except (OSError, ValueError):
        failed.set()
    finally:
        try:
            pipe.close()
        except (OSError, ValueError):
            failed.set()


def _cleanup_metadata_process(proc, reader):
    confirmed = True
    if proc is not None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError:
            confirmed = False
        try:
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            confirmed = False
        try:
            os.killpg(proc.pid, 0)
        except ProcessLookupError:
            pass
        except OSError:
            confirmed = False
        else:
            confirmed = False
    if reader is not None and reader.ident is not None:
        reader.join(timeout=1)
        if reader.is_alive():
            confirmed = False
    return confirmed


def _run_metadata_child_locked(path):
    command = _metadata_child(path)
    try:
        import fcntl
        lock = Path(__file__).open('rb')
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            return {'classification': 'inconclusive', 'signature_hex': None}
    except (ImportError, OSError):
        return {'classification': 'unsupported_platform', 'signature_hex': None}
    proc = None
    reader = None
    output = bytearray()
    overflow, failed = threading.Event(), threading.Event()
    try:
        def limits():
            import resource
            resource.setrlimit(resource.RLIMIT_AS, (METADATA_MEMORY_BYTES, METADATA_MEMORY_BYTES))
            resource.setrlimit(resource.RLIMIT_CPU, (METADATA_TIMEOUT_SECONDS, METADATA_TIMEOUT_SECONDS + 1))
        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, start_new_session=True, preexec_fn=limits)
        reader = threading.Thread(target=_read_limited,
                                  args=(proc.stdout, output, overflow, failed), daemon=True)
        reader.start()
        deadline = time.monotonic() + METADATA_TIMEOUT_SECONDS
        while proc.poll() is None:
            if overflow.is_set() or failed.is_set():
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                reader.join(timeout=1)
                return {'classification': 'technical_error', 'signature_hex': None}
            if time.monotonic() >= deadline:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                reader.join(timeout=1)
                return {'classification': 'timeout', 'signature_hex': None}
            _pause(0.01)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        reader.join(timeout=1)
        if reader.is_alive() or failed.is_set() or overflow.is_set() or proc.returncode not in (0, 1, 2, 3, 4, 5):
            return {'classification': 'technical_error', 'signature_hex': None}
        from zip_d215e import _validate_child_output
        return _validate_child_output(bytes(output))
    except (OSError, ValueError, TypeError):
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            except (OSError, ProcessLookupError):
                pass
        return {'classification': 'technical_error', 'signature_hex': None}
    finally:
        try:
            cleanup_confirmed = _cleanup_metadata_process(proc, reader)
        finally:
            lock.close()
        if not cleanup_confirmed:
            return {'classification': 'technical_error', 'signature_hex': None}


def _run_metadata_child(path):
    try:
        with _shared_lock():
            return _run_metadata_child_locked(path)
    except BlockingIOError:
        return {'classification': 'inconclusive', 'signature_hex': None}
    except (OSError, ImportError):
        return {'classification': 'technical_error', 'signature_hex': None}


def supervise_metadata(path):
    if sys.platform != 'linux':
        return {'classification': 'unsupported_platform', 'signature_hex': None}
    return _run_metadata_child(path)


def supervise(path):
    if sys.platform != 'linux':
        return {'classification': 'unsupported_platform'}
    script = Path(__file__).resolve()
    try:
        proc = subprocess.Popen([sys.executable, '-B', str(script), '--child', str(path)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            output, _ = proc.communicate(timeout=TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
            return {'classification': 'timeout'}
        if proc.returncode != 0 or len(output) > 4096:
            return {'classification': 'technical_error'}
        parsed = json.loads(output)
        allowed = {'zip_recognized', 'invalid_input', 'read_error', 'limit_exceeded'}
        if not isinstance(parsed, dict) or parsed.get('classification') not in allowed:
            return {'classification': 'technical_error'}
        signature = parsed.get('signature_hex')
        if signature is not None and (not isinstance(signature, str) or not re.fullmatch('[0-9a-f]{8}', signature)):
            return {'classification': 'technical_error'}
        result = {'classification': parsed['classification'], 'signature_hex': signature}
        if parsed['classification'] == 'zip_recognized':
            methods = parsed.get('compression_methods')
            encrypted = parsed.get('encryption_flag_present')
            strong = parsed.get('strong_encryption_flag_present')
            if (not isinstance(methods, list) or len(methods) > 1000
                or any(type(value) is not int or not 0 <= value <= 65535 for value in methods)
                or type(encrypted) is not bool or type(strong) is not bool):
                return {'classification': 'technical_error'}
            result.update(compression_methods=methods, encryption_flag_present=encrypted,
                          strong_encryption_flag_present=strong)
        return result
    except (OSError, ValueError, TypeError):
        return {'classification': 'technical_error'}


def main():
    if len(sys.argv) == 3 and sys.argv[1] == '--metadata-child' and sys.platform == 'linux':
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (METADATA_MEMORY_BYTES, METADATA_MEMORY_BYTES))
        resource.setrlimit(resource.RLIMIT_CPU, (METADATA_TIMEOUT_SECONDS, METADATA_TIMEOUT_SECONDS + 1))
        from zip_d215e_worker import main as worker_main
        return worker_main(['--supervised-worker', sys.argv[2]])
    if len(sys.argv) == 3 and sys.argv[1] == '--child' and sys.platform == 'linux':
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
        resource.setrlimit(resource.RLIMIT_CPU, (TIMEOUT_SECONDS, TIMEOUT_SECONDS + 1))
        from zip_bounded import inspect
        print(json.dumps(inspect(sys.argv[2]), sort_keys=True))
        return 0
    result = supervise(sys.argv[1]) if len(sys.argv) == 2 else {'classification': 'invalid_input'}
    print(json.dumps(result, sort_keys=True))
    return 0 if result.get('classification') == 'zip_recognized' else 1


if __name__ == '__main__':
    sys.exit(main())
