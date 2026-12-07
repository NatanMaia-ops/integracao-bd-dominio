"""Synthetic Windows Job Object adapter; not approved for real backups."""

import ctypes
import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
import contextlib
from pathlib import Path

_path = Path(__file__).resolve().parents[2] / 'scripts' / 'supervise_sqlanywhere17_metadata.py'
_spec = importlib.util.spec_from_file_location('_ibd_windows_job', _path)
_job = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_job)
MEMORY_BYTES = 256 * 1024 * 1024
TIMEOUT_SECONDS = 15
MAX_STDOUT = 4096
MAX_CONCURRENT = 1
_inspection_lock = threading.Lock()


class WindowsJob(_job.Job):
    def __init__(self):
        super().__init__()
        limits = _job.ExtendedLimit()
        limits.BasicLimitInformation.LimitFlags = 0x00002000 | 0x00000200
        limits.JobMemoryLimit = MEMORY_BYTES
        if not self.api.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            self.close()
            raise RuntimeError('job limit unavailable')


def run_synthetic(command, timeout=TIMEOUT_SECONDS, *, job_factory=WindowsJob, resume=None):
    kwargs = {'job_factory': job_factory}
    if resume is not None:
        kwargs['resume'] = resume
    return _job.supervise(command, b'', timeout, **kwargs)


def inspect_synthetic(path):
    if os.name != 'nt':
        return {'classification': 'unsupported_platform'}
    script = Path(__file__).with_name('zip_bounded.py').resolve()
    outcome = run_synthetic([sys.executable, '-B', str(script), str(path)])
    if outcome['motivo'] != 'concluido' or not outcome['limpeza_confirmada']:
        return {'classification': 'technical_error'}
    try:
        parsed = json.loads(outcome['output'])
        classification = parsed['classification']
        signature = parsed.get('signature_hex')
        allowed = {'zip_recognized', 'invalid_input', 'read_error', 'limit_exceeded'}
        if classification not in allowed or (signature is not None and
                (type(signature) is not str or re.fullmatch('[0-9a-f]{8}', signature) is None)):
            raise ValueError('invalid output')
        result = {'classification': classification, 'signature_hex': signature}
        if classification == 'zip_recognized':
            methods = parsed['compression_methods']
            encrypted = parsed['encryption_flag_present']
            strong = parsed['strong_encryption_flag_present']
            if (type(methods) is not list or len(methods) > 1000 or
                    any(type(x) is not int or not 0 <= x <= 65535 for x in methods) or
                    type(encrypted) is not bool or type(strong) is not bool):
                raise ValueError('invalid output')
            result.update(compression_methods=methods, encryption_flag_present=encrypted,
                          strong_encryption_flag_present=strong)
        return result
    except (KeyError, TypeError, ValueError):
        return {'classification': 'technical_error'}


@contextlib.contextmanager
def _named_mutex():
    if os.name != 'nt':
        raise OSError('unsupported platform')
    api = ctypes.WinDLL('kernel32.dll', use_last_error=True, winmode=0x00000800)
    api.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p)
    api.CreateMutexW.restype = ctypes.c_void_p
    api.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    api.WaitForSingleObject.restype = ctypes.c_uint32
    api.ReleaseMutex.argtypes = (ctypes.c_void_p,)
    api.ReleaseMutex.restype = ctypes.c_bool
    api.CloseHandle.argtypes = (ctypes.c_void_p,)
    api.CloseHandle.restype = ctypes.c_bool
    handle = api.CreateMutexW(None, False, 'Local\\IBD-D215E-ZIP-INSPECTION')
    if not handle:
        raise OSError('mutex unavailable')
    acquired = False
    try:
        acquired = api.WaitForSingleObject(handle, 0) in (0, 0x80)
        if not acquired:
            raise TimeoutError('inspection already active')
        yield
    finally:
        if acquired:
            api.ReleaseMutex(handle)
        api.CloseHandle(handle)


def _exchange_without_stderr_buffer(process, payload, deadline):
    output = bytearray()
    overflow, failed = threading.Event(), threading.Event()

    def read(name):
        count = 0
        try:
            while True:
                chunk = os.read(getattr(process, name).fileno(), 4096)
                if not chunk:
                    return
                count += len(chunk)
                if count > MAX_STDOUT:
                    overflow.set()
                    return
                if name == 'stdout':
                    output.extend(chunk)
        except (OSError, ValueError):
            failed.set()

    def write():
        try:
            process.stdin.write(payload)
            process.stdin.close()
        except (OSError, ValueError):
            failed.set()

    threads = [threading.Thread(target=read, args=(name,), daemon=True)
               for name in ('stdout', 'stderr')]
    threads.append(threading.Thread(target=write, daemon=True))
    for thread in threads:
        thread.start()
    while process.poll() is None:
        if overflow.is_set() or failed.is_set():
            raise ValueError('invalid pipe')
        if time.monotonic() >= deadline:
            raise subprocess.TimeoutExpired('worker', 0)
        time.sleep(0.01)
    for thread in threads:
        thread.join(timeout=max(0, min(0.5, deadline - time.monotonic())))
    if overflow.is_set() or failed.is_set() or any(thread.is_alive() for thread in threads):
        raise ValueError('invalid pipe')
    return bytes(output)


def _metadata_output_only(command, timeout):
    if not _inspection_lock.acquire(blocking=False):
        raise TimeoutError('inspection already active')
    try:
        with _named_mutex():
            previous = _job.MAX_OUTPUT
            _job.MAX_OUTPUT = MAX_STDOUT
            try:
                return _job.supervise(command, b'', timeout, job_factory=WindowsJob,
                                      exchange=_exchange_without_stderr_buffer)
            finally:
                _job.MAX_OUTPUT = previous
    finally:
        _inspection_lock.release()


def inspect_metadata_synthetic(path):
    if os.name != 'nt':
        return {'classification': 'unsupported_platform', 'signature_hex': None}
    script = Path(__file__).with_name('zip_d215e_worker.py').resolve()
    try:
        outcome = _metadata_output_only([sys.executable, '-B', str(script), '--supervised-worker', str(path)],
                                        TIMEOUT_SECONDS)
    except TimeoutError:
        return {'classification': 'inconclusive', 'signature_hex': None}
    except Exception:
        return {'classification': 'technical_error', 'signature_hex': None}
    if outcome['motivo'] != 'concluido' or not outcome['limpeza_confirmada']:
        classification = 'timeout' if outcome.get('motivo') == 'timeout' else 'technical_error'
        return {'classification': classification, 'signature_hex': None}
    from zip_d215e import _validate_child_output
    return _validate_child_output(outcome.get('output'))
