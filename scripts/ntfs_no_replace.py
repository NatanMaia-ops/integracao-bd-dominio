"""Primitiva de promoção Windows, sem garantir custódia ou privacidade.

Não é um gravador privado: o chamador futuro deve manter a identidade do
diretório por handles e comprovar ACLs antes de usar esta primitiva.
"""
import ctypes
import os
import time
from ctypes import wintypes
from pathlib import Path


def promote_no_replace(temporary, final):
    """Renomeia no mesmo diretório sem substituir o destino existente."""
    if os.name != "nt":
        raise RuntimeError("Primitiva disponível somente no Windows")
    source, target = Path(temporary), Path(final)
    if (not source.is_absolute() or not target.is_absolute() or source == target
            or source.parent != target.parent or str(source).startswith("\\\\")):
        raise ValueError("Destino inválido")
    api = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=0x00000800)
    api.MoveFileExW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
    api.MoveFileExW.restype = wintypes.BOOL
    # ERROR_SHARING_VIOLATION (32) pode ser transitório enquanto um leitor
    # externo inspeciona o temporário. Repetir sem habilitar sobrescrita.
    for attempt in range(5):
        if api.MoveFileExW(str(source), str(target), 0x8):
            return
        error_code = ctypes.get_last_error()
        if error_code != 32 or attempt == 4:
            raise ctypes.WinError(error_code, "Promoção NTFS não confirmada")
        time.sleep(0.1 * (2 ** attempt))
