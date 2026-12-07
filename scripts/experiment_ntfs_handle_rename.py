"""Experimento sintético independente de FileRenameInfo no Windows."""
import ctypes
import os
import tempfile
from ctypes import wintypes
from pathlib import Path


ERROR_SHARING_VIOLATION = 32
FILE_RENAME_INFO_CLASS = 3
MOVEFILE_WRITE_THROUGH = 0x8
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _RenameInfo(ctypes.Structure):
    _fields_ = [
        ("replace_if_exists", ctypes.c_ubyte),
        ("root_directory", wintypes.HANDLE),
        ("file_name_length", wintypes.DWORD),
        ("file_name", wintypes.WCHAR * 1),
    ]


def _api():
    if os.name != "nt":
        raise OSError(50, "Windows required")
    kernel = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=0x00000800)
    kernel.CreateFileW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.SetFileInformationByHandle.argtypes = (
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    )
    kernel.SetFileInformationByHandle.restype = wintypes.BOOL
    kernel.MoveFileExW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
    kernel.MoveFileExW.restype = wintypes.BOOL
    kernel.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
    kernel.GetDriveTypeW.restype = wintypes.UINT
    kernel.GetVolumeInformationW.argtypes = (
        wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.LPWSTR, wintypes.DWORD,
    )
    kernel.GetVolumeInformationW.restype = wintypes.BOOL
    return kernel


def _local_ntfs(kernel, path):
    path = Path(path)
    filesystem = ctypes.create_unicode_buffer(64)
    if (not path.anchor or kernel.GetDriveTypeW(path.anchor) != 3
            or not kernel.GetVolumeInformationW(
                path.anchor, None, 0, None, None, None, filesystem, len(filesystem),
            )):
        return False, ctypes.get_last_error()
    if filesystem.value.upper() != "NTFS":
        return False, 50
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except OSError as error:
            return False, getattr(error, "winerror", None) or getattr(error, "errno", None) or 0
        if not part.is_dir() or getattr(info, "st_file_attributes", 0) & 0x400:
            return False, 4393
    return True, 0


def _open(kernel, path, access, share, flags):
    handle = kernel.CreateFileW(str(path), access, share, None, 3, flags, None)
    if handle in (None, INVALID_HANDLE_VALUE):
        return None, ctypes.get_last_error()
    return handle, 0


def _directory_handle(kernel, path, *, destination):
    access = 0x30080 if destination else 0x20080
    # FILE_SHARE_DELETE ausente: a guarda deve continuar bloqueando rename.
    return _open(kernel, path, access, 3, 0x02200000)


def _rename_info_buffer(file_name, root_directory):
    encoded = file_name.encode("utf-16-le")
    name_offset = _RenameInfo.file_name.offset
    # Reserve the structure's WCHAR[1] terminator slot as well as the payload.
    buffer_size = name_offset + len(encoded) + ctypes.sizeof(wintypes.WCHAR)
    buffer = ctypes.create_string_buffer(buffer_size)
    info = ctypes.cast(buffer, ctypes.POINTER(_RenameInfo)).contents
    info.replace_if_exists = 0
    info.root_directory = root_directory or None
    info.file_name_length = len(encoded)
    ctypes.memmove(ctypes.addressof(buffer) + name_offset, encoded, len(encoded))
    return buffer, buffer_size


def _rename_by_handle(kernel, file_handle, *, target, root_directory=None, relative_name=None):
    name = relative_name if root_directory else str(target)
    buffer, size = _rename_info_buffer(name, root_directory)
    if kernel.SetFileInformationByHandle(
        file_handle, FILE_RENAME_INFO_CLASS, buffer, size,
    ):
        return True, 0
    return False, ctypes.get_last_error()


def _move_directory_probe(kernel, source, moved_name):
    moved = source.with_name(moved_name)
    if kernel.MoveFileExW(str(source), str(moved), MOVEFILE_WRITE_THROUGH):
        # This is an isolated synthetic directory. Restore its name immediately.
        if kernel.MoveFileExW(str(moved), str(source), MOVEFILE_WRITE_THROUGH):
            return False, 0
        return False, ctypes.get_last_error()
    return False, ctypes.get_last_error()


def _case(kernel, root, label, guard_parent=False, guard_destination=False,
          negative_file_lock=False, existing_destination=False):
    handles = []
    owned_files = set()
    owned_directories = []
    result = False
    code = 0
    parent_rename_code = None
    destination_rename_code = None
    root_directory_code = None
    try:
        case_dir = root / label
        parent = case_dir / "parent"
        destination = parent / "destination"
        for directory in (case_dir, parent, destination):
            directory.mkdir()
            owned_directories.append(directory)

        if guard_parent:
            handle, code = _directory_handle(kernel, parent, destination=False)
            if not handle:
                return False, code, parent_rename_code, destination_rename_code, root_directory_code
            handles.append(handle)
        destination_handle = None
        if guard_destination:
            destination_handle, code = _directory_handle(kernel, destination, destination=True)
            if not destination_handle:
                return False, code, parent_rename_code, destination_rename_code, root_directory_code
            handles.append(destination_handle)

        if not guard_parent and not guard_destination and not negative_file_lock and not existing_destination:
            _blocked, parent_rename_code = _move_directory_probe(
                kernel, parent, "parent-probe-moved",
            )
            _blocked, destination_rename_code = _move_directory_probe(
                kernel, destination, "destination-probe-moved",
            )
        if guard_parent:
            _blocked, parent_rename_code = _move_directory_probe(
                kernel, parent, "parent-probe-moved",
            )
        if guard_destination:
            _blocked, destination_rename_code = _move_directory_probe(
                kernel, destination, "destination-probe-moved",
            )

        source = destination / "synthetic-source.tmp"
        final = destination / "synthetic-final.bin"
        payload = ("synthetic-" + label).encode("ascii")
        with source.open("xb") as write_stream:
            owned_files.add(source)
            if write_stream.write(payload) != len(payload):
                raise OSError("Synthetic write failed")
            write_stream.flush()
            os.fsync(write_stream.fileno())
        write_closed = write_stream.closed
        with source.open("rb") as read_stream:
            readback = read_stream.read(len(payload) + 1)
        reread_closed = read_stream.closed
        if not (write_closed and reread_closed and readback == payload):
            raise OSError("Synthetic file handle state invalid")

        if existing_destination:
            final.write_bytes(b"preserve-existing-synthetic")
            owned_files.add(final)

        if negative_file_lock:
            lock, code = _open(kernel, source, 0x80000000, 3, 0x80)
            if not lock:
                return False, code, parent_rename_code, destination_rename_code, root_directory_code
            handles.append(lock)

        # The file handle needs DELETE rights. The negative control opens a
        # conflicting reader first, so this open is expected to return Win32 32.
        source_handle, open_code = _open(kernel, source, 0x10080, 3, 0x80)
        if not source_handle:
            code = open_code
            if negative_file_lock:
                result = code == ERROR_SHARING_VIOLATION and source.exists() and not final.exists()
            return result, code, parent_rename_code, destination_rename_code, root_directory_code
        handles.append(source_handle)

        if existing_destination:
            target_name = final.name
        elif destination_handle:
            target_name = "synthetic-final.bin"
        else:
            target_name = str(final)
        if destination_handle:
            moved, root_directory_code = _rename_by_handle(
                kernel, source_handle, target=final,
                root_directory=destination_handle,
                relative_name=target_name,
            )
        else:
            moved, root_directory_code = _rename_by_handle(
                kernel, source_handle, target=final,
            )
        code = root_directory_code
        if not moved and destination_handle:
            # One-variable differential: retry the same handle rename with a
            # full path and NULL RootDirectory while directory guards stay open.
            moved, code = _rename_by_handle(kernel, source_handle, target=final)
        if not kernel.CloseHandle(source_handle):
            code = ctypes.get_last_error()
            raise OSError(code, "Rename source handle close failed")
        handles.remove(source_handle)
        if existing_destination:
            result = (not moved and code != 0
                      and source.read_bytes() == payload
                      and final.read_bytes() == b"preserve-existing-synthetic")
        else:
            result = moved
            if moved:
                owned_files.add(final)

        if guard_parent or guard_destination:
            result = result and (
                (not guard_parent or bool(parent_rename_code))
                and (not guard_destination or bool(destination_rename_code))
            )
        elif not negative_file_lock and not existing_destination:
            result = result and parent_rename_code == 0 and destination_rename_code == 0
    except Exception as error:
        code = getattr(error, "winerror", None) or getattr(error, "errno", None) or 0
        result = False
    finally:
        for handle in reversed(handles):
            try:
                if not kernel.CloseHandle(handle):
                    code = ctypes.get_last_error() or code
                    result = False
            except Exception:
                result = False
        for path in owned_files:
            try:
                path.unlink(missing_ok=True)
            except Exception:
                result = False
        for directory in reversed(owned_directories):
            try:
                directory.rmdir()
            except Exception:
                result = False
    return result, code, parent_rename_code, destination_rename_code, root_directory_code


def run():
    try:
        kernel = _api()
        temp_root = Path(tempfile.gettempdir())
        valid, code = _local_ntfs(kernel, temp_root)
        if not valid:
            raise OSError(code, "Local NTFS temp unavailable")
        root = Path(tempfile.mkdtemp(prefix="ibd-h055-rename-", dir=temp_root))
    except Exception as error:
        code = getattr(error, "winerror", None) or getattr(error, "errno", None) or 0
        for label in "ABCDE":
            print(f"{label} FAIL Win32={code}")
        return 1

    results = []
    cleanup_code = 0
    try:
        results.append(("A", *_case(kernel, root, "A")))
        results.append(("B", *_case(kernel, root, "B", guard_destination=True)))
        results.append(("C", *_case(
            kernel, root, "C", guard_parent=True, guard_destination=True,
        )))
        results.append(("D", *_case(kernel, root, "D", negative_file_lock=True)))
        results.append(("E", *_case(
            kernel, root, "E", guard_destination=True, existing_destination=True,
        )))
    finally:
        try:
            root.rmdir()
        except OSError as error:
            cleanup_code = getattr(error, "winerror", None) or getattr(error, "errno", None) or 0

    if cleanup_code:
        results = [(label, False, cleanup_code, parent_code, destination_code, root_code)
                   for label, _passed, _code, parent_code, destination_code, root_code in results]
    for label, passed, code, parent_code, destination_code, root_code in results:
        line = f"{label} {'PASS' if passed else 'FAIL'} Win32={code}"
        if parent_code is not None:
            line += f" ParentRename={parent_code}"
        if destination_code is not None:
            line += f" DestinationRename={destination_code}"
        if root_code is not None:
            line += f" RootDirectory={root_code}"
        print(line)
    return 0 if all(passed for _label, passed, _code, _parent, _destination, _root in results) else 1


if __name__ == "__main__":
    raise SystemExit(run())
