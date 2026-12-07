"""Teste real de promoção com conteúdo exclusivamente sintético; não prova ACL."""
import ctypes
import importlib.util
import os
from pathlib import Path

import pytest

path = Path(__file__).resolve().parents[1] / "scripts" / "ntfs_no_replace.py"
spec = importlib.util.spec_from_file_location("ntfs_no_replace", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.mark.skipif(os.name != "nt", reason="Somente Windows")
def test_real_ntfs_no_replace(tmp_path):
    api = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=0x00000800)
    fs = ctypes.create_unicode_buffer(64)
    ok = api.GetVolumeInformationW(str(tmp_path.anchor), None, 0, None, None, None, fs, len(fs))
    if not ok or fs.value.upper() != "NTFS":
        pytest.skip("Volume NTFS não confirmado")
    first = tmp_path / "previous.bin"
    first.write_bytes(b"previous synthetic")
    temporary = tmp_path / "staged.bin"
    with temporary.open("xb") as stream:
        stream.write(b"new synthetic")
        stream.flush()
        os.fsync(stream.fileno())
    original = temporary.stat()
    with pytest.raises(FileExistsError):
        temporary.open("xb")
    with pytest.raises(OSError):
        module.promote_no_replace(temporary, first)
    assert first.read_bytes() == b"previous synthetic"
    assert temporary.read_bytes() == b"new synthetic"
    final = tmp_path / "new.bin"
    module.promote_no_replace(temporary, final)
    assert final.read_bytes() == b"new synthetic" and not temporary.exists()
    moved = final.stat()
    assert (moved.st_dev, moved.st_ino) == (original.st_dev, original.st_ino)


@pytest.mark.skipif(os.name != "nt", reason="Somente Windows")
def test_temporary_file_share_violation_32_then_promotion_after_close(tmp_path):
    api = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=0x00000800)
    api.CreateFileW.argtypes = (ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p)
    api.CreateFileW.restype = ctypes.c_void_p
    api.CloseHandle.argtypes = (ctypes.c_void_p,)
    temporary, final = tmp_path / "locked.tmp", tmp_path / "published.bin"
    temporary.write_bytes(b"synthetic locked source")
    handle = api.CreateFileW(str(temporary), 0x80000000, 3, None, 3, 0x80, None)
    assert handle not in (None, ctypes.c_void_p(-1).value)
    try:
        with pytest.raises(OSError) as error:
            module.promote_no_replace(temporary, final)
        assert error.value.winerror == 32
        assert temporary.read_bytes() == b"synthetic locked source" and not final.exists()
    finally:
        api.CloseHandle(handle)
    module.promote_no_replace(temporary, final)
    assert final.read_bytes() == b"synthetic locked source" and not temporary.exists()


@pytest.mark.skipif(os.name != "nt", reason="Somente Windows")
def test_directory_protection_handle_does_not_block_child_promotion(tmp_path):
    api = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=0x00000800)
    api.CreateFileW.argtypes = (ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p)
    api.CreateFileW.restype = ctypes.c_void_p
    api.CloseHandle.argtypes = (ctypes.c_void_p,)
    temporary, final = tmp_path / "child.tmp", tmp_path / "child.bin"
    temporary.write_bytes(b"synthetic child")
    handle = api.CreateFileW(str(tmp_path), 0x30080, 3, None, 3, 0x02200000, None)
    assert handle not in (None, ctypes.c_void_p(-1).value)
    try:
        module.promote_no_replace(temporary, final)
    finally:
        api.CloseHandle(handle)
    assert final.read_bytes() == b"synthetic child" and not temporary.exists()


@pytest.mark.skipif(os.name != "nt", reason="Somente Windows")
def test_transient_share_violation_retries_without_replace(monkeypatch, tmp_path):
    calls, delays = [], []

    class MoveFile:
        argtypes = None
        restype = None
        def __call__(self, source, target, flags):
            calls.append((source, target, flags))
            return len(calls) == 2

    class Api:
        MoveFileExW = MoveFile()

    monkeypatch.setattr(module.ctypes, "WinDLL", lambda *_a, **_kw: Api())
    monkeypatch.setattr(module.ctypes, "get_last_error", lambda: 32)
    monkeypatch.setattr(module.time, "sleep", delays.append)
    temporary, final = tmp_path / "transient.tmp", tmp_path / "transient.bin"
    module.promote_no_replace(temporary, final)
    assert len(calls) == 2 and delays == [0.1]
    assert all(call[2] == 0x8 for call in calls)


@pytest.mark.skipif(os.name != "nt", reason="Somente Windows")
def test_reject_relative_or_cross_directory(tmp_path):
    with pytest.raises(ValueError):
        module.promote_no_replace("relative", tmp_path / "dest")
    with pytest.raises(ValueError):
        module.promote_no_replace(tmp_path / "a", tmp_path.parent / "b")
