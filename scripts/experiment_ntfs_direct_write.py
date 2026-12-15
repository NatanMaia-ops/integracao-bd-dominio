"""Ensaio independente: criação exclusiva sob guardas NTFS, dados sintéticos."""
import ctypes
import hashlib
import os
import subprocess
import sys
import tempfile
from ctypes import wintypes
from pathlib import Path


def kernel_api():
    if os.name != 'nt':
        raise RuntimeError('Windows necessário')
    k = ctypes.WinDLL('kernel32.dll', use_last_error=True, winmode=0x800)
    k.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    k.CreateFileW.restype = wintypes.HANDLE
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    return k


def guard(k, path, access):
    h = k.CreateFileW(str(path), access, 3, None, 3, 0x02200000, None)
    if h in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    return h


def run():
    k = kernel_api()
    with tempfile.TemporaryDirectory(prefix='ibd-h056-') as temp:
        root = Path(temp)
        parent = root / 'parent'
        target = parent / 'target'
        target.mkdir(parents=True)
        handles = []
        try:
            handles.append(guard(k, parent, 0x20080))
            handles.append(guard(k, target, 0x30080))
            for path in (parent, target):
                try:
                    path.rename(path.with_name(path.name + '-moved'))
                except OSError:
                    continue
                raise RuntimeError('Guarda não bloqueou renomeação')
            previous = target / 'previous.bin'
            previous.write_bytes(b'previous synthetic')
            try:
                with previous.open('xb'):
                    raise RuntimeError('Sobrescrita permitida')
            except FileExistsError:
                pass
            data = b'synthetic snapshot content'
            final = target / 'candidate.bin'
            with final.open('xb') as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            assert final.read_bytes() == data
            # Resultado é considerado concluído apenas após releitura e hash.
            assert hashlib.sha256(final.read_bytes()).digest() == hashlib.sha256(data).digest()
            assert previous.read_bytes() == b'previous synthetic'
            print('DIRECT PASS')
            print('GUARDS PASS')
            print('EXISTING PASS')
            # Interrupção deixa arquivo parcial: nunca é elegível somente por existir.
            partial = target / 'partial.bin'
            child = "import os,sys; f=open(sys.argv[1],'xb'); f.write(b'partial'); f.flush(); os.fsync(f.fileno()); os._exit(19)"
            proc = subprocess.run([sys.executable, '-I', '-c', child, str(partial)], capture_output=True)
            assert proc.returncode == 19 and partial.read_bytes() == b'partial'
            assert hashlib.sha256(partial.read_bytes()).digest() != hashlib.sha256(data).digest()
            assert previous.read_bytes() == b'previous synthetic'
            print('INTERRUPTION PASS')
            return 0
        finally:
            for handle in reversed(handles):
                k.CloseHandle(handle)


if __name__ == '__main__':
    try:
        raise SystemExit(run())
    except Exception as error:
        print('FAIL Win32=' + str(getattr(error, 'winerror', None) or 0))
        raise SystemExit(1)
