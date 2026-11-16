"""Desafio efêmero do processo supervisor para ensaios locais opt-in."""

import ctypes
import os
import secrets
import sys
from ctypes import wintypes

CHALLENGE_KEY = "IBD_LAB_CHILD_CHALLENGE"
PARENT_KEY = "IBD_LAB_PARENT_PID"


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def observed_parent_pid(child_pid):
    """Consultar o PPID no snapshot de processos do Windows, sem linha de comando."""
    if sys.platform != "win32" or not isinstance(child_pid, int) or child_pid <= 0:
        raise RuntimeError("Observação de processo indisponível")
    kernel = ctypes.WinDLL("kernel32.dll", winmode=0x00000800)
    kernel.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
    kernel.Process32FirstW.restype = wintypes.BOOL
    kernel.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
    kernel.Process32NextW.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.CreateToolhelp32Snapshot(0x00000002, 0)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise RuntimeError("Snapshot de processos indisponível")
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        found = kernel.Process32FirstW(handle, ctypes.byref(entry))
        while found:
            if entry.th32ProcessID == child_pid:
                return int(entry.th32ParentProcessID)
            found = kernel.Process32NextW(handle, ctypes.byref(entry))
        raise RuntimeError("Processo filho não observado")
    finally:
        if not kernel.CloseHandle(handle):
            raise RuntimeError("Falha ao fechar observação de processos")


def prepare_child(environment):
    """Enviar segredo aleatório por ambiente e stdin, nunca na linha de comando."""
    child_environment = dict(environment)
    challenge = secrets.token_hex(32)
    child_environment[CHALLENGE_KEY] = challenge
    child_environment[PARENT_KEY] = str(os.getpid())
    return child_environment, challenge + "\n"


def accept_child(environment=None, *, stream=None):
    """Falhar antes de qualquer conexão se o filho não vier do fluxo supervisionado."""
    environment = os.environ if environment is None else environment
    stream = sys.stdin if stream is None else stream
    challenge = environment.get(CHALLENGE_KEY, "")
    parent = environment.get(PARENT_KEY, "")
    if (
        len(challenge) != 64
        or any(char not in "0123456789abcdef" for char in challenge)
        or not parent.isdecimal()
        or len(parent) > 10
        or int(parent) != os.getppid()
        or stream.isatty()
    ):
        return False
    try:
        received = stream.readline(66)
    except Exception:  # noqa: BLE001 - entrada inválida nunca deve abrir conexão
        return False
    return secrets.compare_digest(received, challenge + "\n")
