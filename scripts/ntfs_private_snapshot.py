"""Gravação privada Windows limitada a uma pasta dedicada de homologação."""
import ctypes
import importlib.util
import json
import os
import re
import secrets
from contextlib import ExitStack
from ctypes import wintypes
from pathlib import Path

from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio.snapshots import validate_snapshot


def _api():
    if os.name != "nt":
        raise RuntimeError("Windows necessário")
    kernel = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=0x00000800)
    adv = ctypes.WinDLL("advapi32.dll", use_last_error=True, winmode=0x00000800)
    kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.GetFileInformationByHandle.argtypes = (wintypes.HANDLE, ctypes.c_void_p)
    kernel.GetFileInformationByHandle.restype = wintypes.BOOL
    kernel.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
    kernel.GetDriveTypeW.restype = wintypes.UINT
    kernel.GetVolumeInformationW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.LPWSTR, wintypes.DWORD)
    kernel.GetVolumeInformationW.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = (ctypes.c_void_p,)
    adv.GetSecurityInfo.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    adv.GetSecurityInfo.restype = wintypes.DWORD
    adv.GetSecurityDescriptorControl.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.WORD), ctypes.POINTER(wintypes.DWORD))
    adv.GetAclInformation.argtypes = (ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_int)
    adv.GetAce.argtypes = (ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))
    adv.ConvertSidToStringSidW.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    return kernel, adv


class _Info(ctypes.Structure):
    _fields_ = [("attributes", wintypes.DWORD), ("creation", wintypes.FILETIME), ("access", wintypes.FILETIME),
                ("modified", wintypes.FILETIME), ("volume", wintypes.DWORD), ("size_high", wintypes.DWORD),
                ("size_low", wintypes.DWORD), ("links", wintypes.DWORD), ("index_high", wintypes.DWORD), ("index_low", wintypes.DWORD)]


def _identity(kernel, handle, directory):
    info = _Info()
    if not kernel.GetFileInformationByHandle(handle, ctypes.byref(info)):
        raise ValueError("Objeto não confirmado")
    if info.attributes & 0x400 or bool(info.attributes & 0x10) != directory or (not directory and info.links != 1):
        raise ValueError("Objeto incompatível")
    return info.volume, info.index_high, info.index_low


def _sid_string(kernel, adv, sid):
    value = ctypes.c_void_p()
    if not adv.ConvertSidToStringSidW(sid, ctypes.byref(value)):
        raise ValueError("Identidade não confirmada")
    try:
        return ctypes.wstring_at(value)
    finally:
        kernel.LocalFree(value)


def _current_sid(kernel, adv):
    adv.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
    adv.GetTokenInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    token = wintypes.HANDLE()
    if not adv.OpenProcessToken(kernel.GetCurrentProcess(), 8, ctypes.byref(token)):
        raise ValueError("Identidade não confirmada")
    try:
        needed = wintypes.DWORD()
        adv.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))
        if not needed.value or needed.value > 65536:
            raise ValueError("Identidade não confirmada")
        buf = ctypes.create_string_buffer(needed.value)
        if not adv.GetTokenInformation(token, 1, buf, needed, ctypes.byref(needed)):
            raise ValueError("Identidade não confirmada")
        return _sid_string(kernel, adv, ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0])
    finally:
        kernel.CloseHandle(token)


def _check_dacl(kernel, adv, handle, operator, *, directory):
    acl, descriptor, owner = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    if adv.GetSecurityInfo(handle, 1, 5, ctypes.byref(owner), None, ctypes.byref(acl), None, ctypes.byref(descriptor)) != 0:
        raise ValueError("DACL indisponível")
    try:
        control, revision = wintypes.WORD(), wintypes.DWORD()
        if not acl.value or not adv.GetSecurityDescriptorControl(descriptor, ctypes.byref(control), ctypes.byref(revision)):
            raise ValueError("DACL inválida")
        if directory and not control.value & 0x1000:
            raise ValueError("Herança de diretório não protegida")
        class AclInfo(ctypes.Structure):
            _fields_ = [("count", wintypes.DWORD), ("used", wintypes.DWORD), ("free", wintypes.DWORD)]
        info = AclInfo()
        if not adv.GetAclInformation(acl, ctypes.byref(info), ctypes.sizeof(info), 2) or info.count > 16:
            raise ValueError("DACL inválida")
        allowed = {operator, "S-1-5-18", "S-1-5-32-544"}
        if not owner.value or _sid_string(kernel, adv, owner) not in allowed:
            raise ValueError("Proprietário incompatível")
        found = set()
        for index in range(info.count):
            ace = ctypes.c_void_p()
            if not adv.GetAce(acl, index, ctypes.byref(ace)):
                raise ValueError("DACL inválida")
            header = ctypes.string_at(ace, 4)
            if header[0] != 0 or (directory and header[1] & 0x10):
                raise ValueError("DACL incompatível")
            sid = _sid_string(kernel, adv, ace.value + 8)
            if sid not in allowed:
                raise ValueError("DACL incompatível")
            found.add(sid)
        if found != allowed:
            raise ValueError("DACL incompleta")
    finally:
        kernel.LocalFree(descriptor)


def validate_private_directory(directory, *, operator_sid, operational_dirs):
    """Pré-valida a custódia antes da conexão; a escrita repete todas as guardas."""
    if type(operator_sid) is not str or re.fullmatch(r"S-1-5-21-(?:[0-9]+-){3}[0-9]+", operator_sid) is None:
        raise ValueError("Identidade inválida")
    target = Path(directory)
    if (not target.is_absolute() or str(target).startswith("\\\\") or ".." in target.parts
            or not target.name.startswith("IBD-HOMOLOGACAO-")
            or type(operational_dirs) not in (tuple, list) or not operational_dirs):
        raise ValueError("Destino inválido")
    project = Path(__file__).resolve().parents[1]
    for forbidden in (project, *(Path(item) for item in operational_dirs)):
        if not forbidden.is_absolute() or target == forbidden or forbidden in target.parents or target in forbidden.parents:
            raise ValueError("Destino não isolado")
    kernel, adv = _api()
    if _current_sid(kernel, adv) != operator_sid:
        raise ValueError("Identidade divergente")
    fs = ctypes.create_unicode_buffer(64)
    if kernel.GetDriveTypeW(target.anchor) != 3 or not kernel.GetVolumeInformationW(target.anchor, None, 0, None, None, None, fs, len(fs)) or fs.value.upper() != "NTFS":
        raise ValueError("Volume incompatível")
    with ExitStack() as stack:
        for directory_part in (*reversed(target.parents), target):
            desired_access = 0x30080 if directory_part == target else 0x20080
            handle = kernel.CreateFileW(str(directory_part), desired_access, 3, None, 3, 0x02200000, None)
            if handle in (None, ctypes.c_void_p(-1).value):
                raise ValueError("Diretório não confirmado")
            stack.callback(kernel.CloseHandle, handle)
            _identity(kernel, handle, True)
        _check_dacl(kernel, adv, handle, operator_sid, directory=True)
    return True


def write_private_snapshot(directory, payload, *, operator_sid, operational_dirs):
    """Grava JSON v1 após guarda da sessão; o chamador garante close SQL anterior."""
    if type(payload) is not bytes or len(payload) > data_limits().snapshot_bytes:
        raise ValueError("Conteúdo inválido")
    data = json.loads(payload)
    validate_snapshot(data)
    if data["version"] != 1:
        raise ValueError("Versão inválida")
    if type(operator_sid) is not str or re.fullmatch(r"S-1-5-21-(?:[0-9]+-){3}[0-9]+", operator_sid) is None:
        raise ValueError("Identidade inválida")
    target = Path(directory)
    if (not target.is_absolute() or str(target).startswith("\\\\") or ".." in target.parts
            or not target.name.startswith("IBD-HOMOLOGACAO-") or type(operational_dirs) not in (tuple, list) or not operational_dirs):
        raise ValueError("Destino inválido")
    project = Path(__file__).resolve().parents[1]
    for forbidden in (project, *(Path(item) for item in operational_dirs)):
        if not forbidden.is_absolute() or target == forbidden or forbidden in target.parents or target in forbidden.parents:
            raise ValueError("Destino não isolado")
    kernel, adv = _api()
    if _current_sid(kernel, adv) != operator_sid:
        raise ValueError("Identidade divergente")
    fs = ctypes.create_unicode_buffer(64)
    if kernel.GetDriveTypeW(target.anchor) != 3 or not kernel.GetVolumeInformationW(target.anchor, None, 0, None, None, None, fs, len(fs)) or fs.value.upper() != "NTFS":
        raise ValueError("Volume incompatível")
    name = data["snapshot_id"] + ".snapshot.json"
    final = target / name
    temporary = target / (".ibd-" + secrets.token_hex(16) + ".tmp")
    with ExitStack() as stack:
        for directory_part in (*reversed(target.parents), target):
            # O destino pede DELETE, mantendo FILE_SHARE_DELETE ausente.
            # O Windows então recusa renomeá-lo enquanto este handle existir.
            desired_access = 0x30080 if directory_part == target else 0x20080
            handle = kernel.CreateFileW(str(directory_part), desired_access, 3, None, 3, 0x02200000, None)
            if handle in (None, ctypes.c_void_p(-1).value):
                raise ValueError("Diretório não confirmado")
            stack.callback(kernel.CloseHandle, handle)
            _identity(kernel, handle, True)
        _check_dacl(kernel, adv, handle, operator_sid, directory=True)
        created = False
        try:
            with temporary.open("xb") as stream:
                created = True
                import msvcrt
                handle_file = msvcrt.get_osfhandle(stream.fileno())
                file_id = _identity(kernel, handle_file, False)
                _check_dacl(kernel, adv, handle_file, operator_sid, directory=False)
                if stream.write(payload) != len(payload):
                    raise ValueError("Gravação incompleta")
                stream.flush()
                os.fsync(stream.fileno())
            with temporary.open("rb") as stream:
                handle_file = msvcrt.get_osfhandle(stream.fileno())
                if _identity(kernel, handle_file, False) != file_id:
                    raise ValueError("Arquivo divergente")
                _check_dacl(kernel, adv, handle_file, operator_sid, directory=False)
                actual = stream.read(len(payload) + 1)
            if actual != payload:
                raise ValueError("Conteúdo divergente")
            validate_snapshot(json.loads(actual))
            spec = importlib.util.spec_from_file_location("ibd_ntfs_promotion", Path(__file__).with_name("ntfs_no_replace.py"))
            if spec is None or spec.loader is None:
                raise ValueError("Promoção indisponível")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.promote_no_replace(temporary, final)
            created = False
            with final.open("rb") as stream:
                handle_file = msvcrt.get_osfhandle(stream.fileno())
                if _identity(kernel, handle_file, False) != file_id:
                    raise ValueError("Arquivo divergente")
                _check_dacl(kernel, adv, handle_file, operator_sid, directory=False)
                if stream.read(len(payload) + 1) != payload:
                    raise ValueError("Conteúdo divergente")
            return final
        finally:
            if created:
                temporary.unlink()
