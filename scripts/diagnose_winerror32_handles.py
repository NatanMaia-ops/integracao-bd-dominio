"""Diagnóstico independente de compartilhamento MoveFileExW, somente sintético."""
import ctypes
import os
import tempfile
from ctypes import wintypes
from pathlib import Path


ERROR_SHARING_VIOLATION = 32
MOVEFILE_WRITE_THROUGH = 0x8
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


def _kernel():
    if os.name != "nt":
        raise OSError(50, "Windows necessário")
    api = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=0x00000800)
    api.CreateFileW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    api.CreateFileW.restype = wintypes.HANDLE
    api.CloseHandle.argtypes = (wintypes.HANDLE,)
    api.CloseHandle.restype = wintypes.BOOL
    api.MoveFileExW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
    api.MoveFileExW.restype = wintypes.BOOL
    api.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
    api.GetDriveTypeW.restype = wintypes.UINT
    api.GetVolumeInformationW.argtypes = (
        wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.LPWSTR, wintypes.DWORD,
    )
    api.GetVolumeInformationW.restype = wintypes.BOOL
    return api


def _check_local_ntfs(api, path):
    path = Path(path)
    volume = path.anchor
    filesystem = ctypes.create_unicode_buffer(64)
    if (not volume or api.GetDriveTypeW(volume) != 3
            or not api.GetVolumeInformationW(
                volume, None, 0, None, None, None, filesystem, len(filesystem),
            )):
        return False, ctypes.get_last_error()
    if filesystem.value.upper() != "NTFS":
        return False, 50
    for component in (*reversed(path.parents), path):
        try:
            info = component.lstat()
        except OSError as error:
            return False, getattr(error, "winerror", None) or getattr(error, "errno", None) or 0
        if (not component.is_dir() or getattr(info, "st_file_attributes", 0) & 0x400):
            return False, 4393
    return True, 0


def _open_directory(api, path, *, destination):
    # FILE_SHARE_DELETE é deliberadamente omitido, como na guarda de produção.
    access = 0x30080 if destination else 0x20080
    handle = api.CreateFileW(str(path), access, 3, None, 3, 0x02200000, None)
    if handle in (None, INVALID_HANDLE_VALUE):
        raise OSError(ctypes.get_last_error(), "Directory handle unavailable")
    return handle


def _open_locked_file(api, path):
    # Controle negativo: GENERIC_READ, compartilhamento READ|WRITE, sem DELETE.
    handle = api.CreateFileW(str(path), 0x80000000, 3, None, 3, 0x80, None)
    if handle in (None, INVALID_HANDLE_VALUE):
        raise OSError(ctypes.get_last_error(), "File handle unavailable")
    return handle


def _scenario(api, root, label, guards, locked_file=False):
    handles = []
    created_files = set()
    created_directories = []
    code = 0
    passed = False
    try:
        case_dir = root / label
        parent = case_dir / "parent"
        destination = parent / "destination"
        for directory in (case_dir, parent, destination):
            directory.mkdir()
            created_directories.append(directory)

        source = destination / "synthetic-source.tmp"
        final = destination / "synthetic-final.bin"
        with source.open("xb") as write_stream:
            created_files.add(source)
            payload = ("synthetic-" + label).encode("ascii")
            if write_stream.write(payload) != len(payload):
                raise OSError("Synthetic write incomplete")
            write_stream.flush()
            os.fsync(write_stream.fileno())
        write_closed = write_stream.closed

        with source.open("rb") as read_stream:
            readback = read_stream.read(len(payload) + 1)
        reread_closed = read_stream.closed

        # Both Python file handles must be closed immediately before rename.
        if not write_closed or not reread_closed or readback != payload:
            raise OSError("Synthetic file handle state invalid")

        if "parent" in guards:
            handles.append(_open_directory(api, parent, destination=False))
        if "destination" in guards:
            handles.append(_open_directory(api, destination, destination=True))
        if locked_file:
            handles.append(_open_locked_file(api, source))

        moved = bool(api.MoveFileExW(str(source), str(final), MOVEFILE_WRITE_THROUGH))
        code = 0 if moved else ctypes.get_last_error()
        if locked_file:
            passed = (not moved and code == ERROR_SHARING_VIOLATION
                      and source.exists() and not final.exists())
        else:
            if moved:
                created_files.add(final)
            passed = (moved and final.read_bytes() == payload and not source.exists())
    except Exception as error:
        code = getattr(error, "winerror", None) or getattr(error, "errno", None) or 0
        passed = False
    finally:
        for handle in reversed(handles):
            try:
                if not api.CloseHandle(handle):
                    code = ctypes.get_last_error() or code
                    passed = False
            except Exception:
                passed = False
        for path in created_files:
            try:
                path.unlink(missing_ok=True)
            except Exception:
                passed = False
        for directory in reversed(created_directories):
            try:
                directory.rmdir()
            except Exception:
                passed = False
    return passed, code


def run():
    try:
        api = _kernel()
        temporary_root = Path(tempfile.gettempdir())
        local_ntfs, code = _check_local_ntfs(api, temporary_root)
    except Exception as error:
        code = getattr(error, "winerror", None) or getattr(error, "errno", None) or 0
        print(f"A FAIL Win32={code}")
        print(f"B FAIL Win32={code}")
        print(f"C FAIL Win32={code}")
        print(f"D FAIL Win32={code}")
        return 1
    if not local_ntfs:
        print(f"A FAIL Win32={code}")
        print(f"B FAIL Win32={code}")
        print(f"C FAIL Win32={code}")
        print(f"D FAIL Win32={code}")
        return 1

    root = Path(tempfile.mkdtemp(prefix="ibd-h053-diagnostic-", dir=temporary_root))
    results = []
    cleanup_code = 0
    try:
        results.append(("A", *_scenario(api, root, "A", ())))
        results.append(("B", *_scenario(api, root, "B", ("destination",))))
        results.append(("C", *_scenario(api, root, "C", ("parent", "destination"))))
        results.append(("D", *_scenario(api, root, "D", (), locked_file=True)))
    finally:
        try:
            root.rmdir()
        except OSError as error:
            # Never recursively remove anything the diagnostic did not create.
            cleanup_code = getattr(error, "winerror", None) or getattr(error, "errno", None) or 0
    if cleanup_code:
        results = [(label, False, cleanup_code) for label, _passed, _code in results]
    for label, passed, code in results:
        print(f"{label} {'PASS' if passed else 'FAIL'} Win32={code}")
    return 0 if all(passed for _label, passed, _code in results) else 1


if __name__ == "__main__":
    raise SystemExit(run())
