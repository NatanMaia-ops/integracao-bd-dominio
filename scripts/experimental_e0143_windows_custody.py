"""Experimento local NTFS; não integrado ao sender nem autoriza publicação."""

import ctypes
import json
import os
from contextlib import ExitStack, contextmanager
from ctypes import wintypes
from pathlib import Path

from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio.snapshots import validate_snapshot
from integracao_bd_dominio.sync import _verify_manifest


class _Info(ctypes.Structure):
    _fields_ = [("attributes", wintypes.DWORD), ("created", wintypes.FILETIME),
                ("accessed", wintypes.FILETIME), ("modified", wintypes.FILETIME),
                ("volume", wintypes.DWORD), ("size_high", wintypes.DWORD),
                ("size_low", wintypes.DWORD), ("links", wintypes.DWORD),
                ("index_high", wintypes.DWORD), ("index_low", wintypes.DWORD)]


def _windows_api():
    if os.name != "nt":
        raise RuntimeError("Experimento disponível somente no Windows")
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    api.CreateFileW.restype = wintypes.HANDLE
    api.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Info)]
    api.GetFileInformationByHandle.restype = wintypes.BOOL
    api.GetFileType.argtypes = [wintypes.HANDLE]
    api.GetFileType.restype = wintypes.DWORD
    api.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                             ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    api.ReadFile.restype = wintypes.BOOL
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.CloseHandle.restype = wintypes.BOOL
    return api


def _information(api, handle):
    info = _Info()
    if not api.GetFileInformationByHandle(handle, ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    return info


def _identity(info):
    return info.volume, info.index_high, info.index_low


def _open(api, stack, path, *, directory):
    # READ_ATTRIBUTES para diretórios; GENERIC_READ e compartilhamento apenas
    # de leitura para arquivos. Nunca compartilha exclusão dos objetos fixados.
    access = 0x80 if directory else 0x80000000
    share = 3 if directory else 1
    flags = 0x00200000 | (0x02000000 if directory else 0)
    handle = api.CreateFileW(str(path), access, share, None, 3, flags, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    stack.callback(api.CloseHandle, handle)
    info = _information(api, handle)
    if (info.attributes & 0x400 or bool(info.attributes & 0x10) != directory
            or api.GetFileType(handle) != 1 or (not directory and info.links != 1)):
        raise ValueError("Objeto redirecionado ou incompatível")
    return handle, info


def _read(api, handle, info, limit):
    size = (info.size_high << 32) | info.size_low
    if size > limit:
        raise ValueError("Arquivo excede limite")
    chunks = []
    remaining = size
    while remaining:
        chunk = ctypes.create_string_buffer(min(remaining, 65536))
        received = wintypes.DWORD()
        if not api.ReadFile(handle, chunk, len(chunk), ctypes.byref(received), None):
            raise ctypes.WinError(ctypes.get_last_error())
        if received.value == 0:
            raise ValueError("Leitura incompleta")
        chunks.append(chunk.raw[:received.value])
        remaining -= received.value
    after = _information(api, handle)
    if (_identity(info) != _identity(after) or info.size_high != after.size_high
            or info.size_low != after.size_low or info.links != after.links
            or info.modified.dwLowDateTime != after.modified.dwLowDateTime
            or info.modified.dwHighDateTime != after.modified.dwHighDateTime):
        raise ValueError("Arquivo alterado durante leitura")
    return b"".join(chunks)


@contextmanager
def protect_pair(snapshot_path, manifest_path, *, expected_snapshot, expected_manifest):
    """Fixa caminhos e verifica bytes conhecidos; handles duram até saída do contexto.

    Os bytes esperados devem vir de uma etapa confiável, não dos mesmos caminhos.
    Isso não protege contra comprometimento do processo ou conta privilegiada.
    """
    if type(expected_snapshot) is not bytes or type(expected_manifest) is not bytes:
        raise ValueError("Bytes esperados obrigatórios")
    snapshot, manifest = Path(snapshot_path), Path(manifest_path)
    if (not snapshot.is_absolute() or not manifest.is_absolute()
            or snapshot.anchor.startswith("\\\\") or snapshot.parent != manifest.parent
            or manifest.name != snapshot.name + ".manifest.json"
            or ".." in snapshot.parts or ".." in manifest.parts):
        raise ValueError("Caminhos incompatíveis")
    api = _windows_api()
    with ExitStack() as stack:
        directories = list(reversed(snapshot.parent.parents)) + [snapshot.parent]
        held = []
        for directory in directories:
            _, info = _open(api, stack, directory, directory=True)
            held.append((directory, _identity(info)))
        snapshot_handle, snapshot_info = _open(api, stack, snapshot, directory=False)
        manifest_handle, manifest_info = _open(api, stack, manifest, directory=False)
        # Confere novamente os caminhos depois de fixar toda a cadeia.
        for directory, identity in held:
            _, checked = _open(api, stack, directory, directory=True)
            if _identity(checked) != identity:
                raise ValueError("Diretório substituído")
        for path, identity in ((snapshot, _identity(snapshot_info)), (manifest, _identity(manifest_info))):
            _, checked = _open(api, stack, path, directory=False)
            if _identity(checked) != identity:
                raise ValueError("Arquivo substituído")
        content = _read(api, snapshot_handle, snapshot_info, data_limits().snapshot_bytes)
        raw = _read(api, manifest_handle, manifest_info, 2048)
        if content != expected_snapshot or raw != expected_manifest:
            raise ValueError("Bytes protegidos divergentes")
        data = validate_snapshot(json.loads(content))
        if snapshot.name != f"{data['snapshot_id']}.snapshot.json":
            raise ValueError("Nome de snapshot divergente")
        _verify_manifest(raw, content, data, snapshot.name)
        yield
