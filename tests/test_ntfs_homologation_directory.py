"""Observações reais em Windows: não comprovam direitos efetivos."""
import ctypes
import importlib.util
import os
from pathlib import Path
import re
import subprocess

import pytest

path = Path(__file__).resolve().parents[1] / "scripts" / "ntfs_homologation_directory.py"
spec = importlib.util.spec_from_file_location("ntfs_homologation", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.mark.skipif(os.name != "nt", reason="Somente Windows")
def test_real_new_directory_dacl_and_exclusive_creation(tmp_path):
    result = subprocess.run(["whoami.exe", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, check=True)
    match = re.search(r"S-1-5-21-(?:[0-9]+-){3}[0-9]+", result.stdout)
    assert match is not None
    sid = match.group()
    target = tmp_path / "IBD-HOMOLOGACAO-sintetica"
    module.create_empty_directory(target, sid)
    assert target.is_dir() and not list(target.iterdir())
    # Lê a DACL real pelo Windows; a análise não é prova de acesso efetivo.
    advapi = ctypes.WinDLL("advapi32.dll", use_last_error=True, winmode=0x00000800)
    kernel = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=0x00000800)
    needed = ctypes.c_ulong()
    advapi.GetFileSecurityW(str(target), 4, None, 0, ctypes.byref(needed))
    descriptor = ctypes.create_string_buffer(needed.value)
    assert advapi.GetFileSecurityW(str(target), 4, descriptor, needed, ctypes.byref(needed))
    sddl = ctypes.c_void_p()
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = (ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p)
    assert advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(descriptor, 1, 4, ctypes.byref(sddl), None)
    try:
        text = ctypes.wstring_at(sddl)
    finally:
        kernel.LocalFree.argtypes = (ctypes.c_void_p,)
        kernel.LocalFree(sddl)
    principal_ok = f"(A;OICI;FA;;;{sid})" in text or (
        sid.endswith("-500") and "(A;OICI;FA;;;LA)" in text
    )
    assert text.startswith("D:P") and principal_ok
    assert ";;;WD)" not in text and ";;;BU)" not in text and ";;;AU)" not in text
    with pytest.raises(OSError):
        module.create_empty_directory(target, sid)
    assert target.is_dir() and not list(target.iterdir())


@pytest.mark.skipif(os.name != "nt", reason="Somente Windows")
def test_rejects_relative_and_unc():
    sid = "S-1-5-21-1-2-3-1000"
    for invalid in ("IBD-HOMOLOGACAO-relative", r"\\server\share\IBD-HOMOLOGACAO-test"):
        with pytest.raises(ValueError):
            module.create_empty_directory(invalid, sid)
