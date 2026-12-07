"""Criação experimental de diretório NTFS vazio com DACL explícita.

Não autoriza gravação de dados: não comprova acesso efetivo nem estabilidade
de ancestrais. Não modifica a DACL de diretórios existentes.
"""
import ctypes
import os
import re
from ctypes import wintypes
from pathlib import Path


def create_empty_directory(path, operator_sid):
    if os.name != "nt":
        raise RuntimeError("Windows necessário")
    target = Path(path)
    if (not target.is_absolute() or str(target).startswith("\\\\")
            or not target.name.startswith("IBD-HOMOLOGACAO-")
            or re.fullmatch(r"S-1-5-21-(?:[0-9]+-){3}[0-9]+", operator_sid) is None):
        raise ValueError("Entrada inválida")
    project = Path(__file__).resolve().parents[1]
    if target == project or project in target.parents or ".." in target.parts:
        raise ValueError("Destino inválido")
    kernel = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=0x00000800)
    advapi = ctypes.WinDLL("advapi32.dll", use_last_error=True, winmode=0x00000800)
    kernel.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
    kernel.GetDriveTypeW.restype = wintypes.UINT
    kernel.GetVolumeInformationW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.LPWSTR, wintypes.DWORD)
    kernel.GetVolumeInformationW.restype = wintypes.BOOL
    fs = ctypes.create_unicode_buffer(64)
    if kernel.GetDriveTypeW(target.anchor) != 3 or not kernel.GetVolumeInformationW(target.anchor, None, 0, None, None, None, fs, len(fs)) or fs.value.upper() != "NTFS":
        raise ValueError("Volume incompatível")
    for component in (*reversed(target.parent.parents), target.parent):
        info = component.lstat()
        if not component.is_dir() or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("Caminho redirecionado")

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("length", wintypes.DWORD), ("descriptor", ctypes.c_void_p), ("inherit", wintypes.BOOL)]

    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p)
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    kernel.CreateDirectoryW.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(SecurityAttributes))
    kernel.CreateDirectoryW.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = (ctypes.c_void_p,)
    descriptor = ctypes.c_void_p()
    sddl = f"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{operator_sid})"
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(descriptor), None):
        raise OSError("DACL indisponível")
    try:
        attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
        if not kernel.CreateDirectoryW(str(target), ctypes.byref(attributes)):
            raise OSError("Criação não confirmada")
    finally:
        kernel.LocalFree(descriptor)
