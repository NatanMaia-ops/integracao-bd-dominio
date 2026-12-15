"""Supervisão Windows opt-in com Job Object; sem consultas próprias ao banco."""

import argparse
import ctypes
import getpass
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import warnings
from datetime import date
from ctypes import wintypes
from pathlib import Path

VERIFIER = Path(__file__).with_name("verify_sqlanywhere17_metadata.py")
SEMANTIC = Path(__file__).with_name("verify_sqlanywhere17_semantic.py")
COMPANIES = Path(__file__).with_name("list_sqlanywhere17_companies.py")
ISOLATED = Path(__file__).with_name("extract_sqlanywhere17_isolated.py")
PRIVATE_SNAPSHOT = Path(__file__).with_name("ntfs_private_snapshot.py")
PRIVATE_SQLITE = Path(__file__).with_name("ntfs_private_sqlite.py")
CANDIDATES = Path(__file__).with_name("select_homologation_candidates.py")
COMPANY_RELATION = Path(__file__).with_name("diagnose_company_relationship.py")
COMPANY_FUNCTIONAL = Path(__file__).with_name("diagnose_company_functional.py")
VACATION_DIAGNOSTIC = Path(__file__).with_name("diagnose_vacation_discrepancy.py")
FERIAS_HOMOLOGACAO = Path(__file__).with_name("homologacao") / "diagnose_ferias_sqlanywhere17.py"
DEFAULT_FERIAS_HOMOLOGACAO_MEMORY_MB = 256
DEFAULT_FERIAS_HOMOLOGACAO_TIMEOUT_SECONDS = 30
SNAPSHOT_PREFLIGHT = Path(__file__).with_name("verify_snapshot_availability.py")
ASO_DISCOVERY = Path(__file__).with_name("discover_aso_metadata.py")
ASO_DETAIL = Path(__file__).with_name("detail_aso_candidates.py")
ASO_SOURCES = Path(__file__).with_name("diagnose_aso_sources.py")
FIELDS = ("server", "database", "host", "port", "ca", "ca_sha256", "certificate", "file_identity", "uid", "pwd")
SHMEM_FIELDS = ("server", "database", "file_identity", "uid", "pwd")
ISOLATED_FIELDS = SHMEM_FIELDS + ("empresas", "destino", "contrato", "data_base")


def _isolated_reference_date(value):
    if type(value) is not str:
        raise ValueError("Data de referência inválida")
    try:
        result = date.fromisoformat(value)
    except ValueError:
        raise ValueError("Data de referência inválida") from None
    if result.isoformat() != value:
        raise ValueError("Data de referência inválida")
    return result
WORKER_FAILURES = frozenset({"entrada_invalida", "dependencia_indisponivel", "verificador_indisponivel",
                             "antes_da_conexao", "tentativa_de_conexao", "apos_retorno_da_conexao",
                             "limite_instrucao_falhou", "autocommit_indeterminado",
                             "isolamento_observado_indisponivel", "consulta_propriedades_falhou",
                             "propriedades_inconclusivas", "servidor_banco_divergente", "arquivo_divergente",
                             "usuario_divergente", "protocolo_inconclusivo", "consulta_metadados_falhou",
                             "limpeza_falhou"})
WORKER_CLEANUP_FAILURES = frozenset({"fechamento_cursor_falhou", "rollback_falhou", "fechamento_conexao_falhou"})
SHMEM_PRE_FAILURES = frozenset({"server_invalido", "database_invalido", "sqlconnect_configurado",
                                "file_identity_ausente", "uid_invalido", "senha_vazia", "preparacao_inicial_falhou"})
WORKER_FAILURES = WORKER_FAILURES | SHMEM_PRE_FAILURES
ASO_STAGE_FAILURES = frozenset({"aso_precondicao_falhou", "aso_execucao_sql_falhou",
                                "aso_leitura_falhou", "aso_contrato_falhou",
                                "aso_fechamento_cursor_falhou"})
ASO_SQLSTATES = frozenset({"42000", "42S02", "42S22", "HY000", "HYT00", "HYT01",
                           "07002", "07006", "22007", "22018", "28000", "42501"})


def _aso_odbc_diagnostic(error, driver):
    state = "INDISPONIVEL"
    error_type = getattr(driver, "Error", None)
    if isinstance(error_type, type) and issubclass(error_type, BaseException) and isinstance(error, error_type):
        args = error.args
        if type(args) is tuple and args and type(args[0]) is str and args[0] in ASO_SQLSTATES:
            state = args[0]
    return {"sqlstate": state, "codigo_nativo": "INDISPONIVEL"}
ISOLATED_FAILURES = WORKER_FAILURES | frozenset({"entrada_invalida", "snapshot_v1_invalido",
                                                  "gravacao_privada_falhou", "extracao_falhou",
                                                  "divergencia_dupla_leitura", "passada_1_falhou",
                                                  "passada_2_falhou", "conexao_reutilizada",
                                                  "estrategia_snapshot_removida"})
SUPERVISOR_FAILURES = frozenset({"timeout", "cancelado", "processo_ou_saida_invalida",
                                 "falha_supervisao", "auxiliares_ativos", "limpeza_nao_confirmada",
                                 "execucao_concorrente"})
MAX_INPUT = 16384
MAX_OUTPUT = 131072
CREATE_SUSPENDED = 0x00000004
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
MIN_JOB_MEMORY_MB = 32
MAX_JOB_MEMORY_MB = 16384
MIN_JOB_MEMORY_BYTES = MIN_JOB_MEMORY_MB * 1024 * 1024
MAX_JOB_MEMORY_BYTES = MAX_JOB_MEMORY_MB * 1024 * 1024
ERROR_ALREADY_EXISTS = 183
DEFAULT_LOCK_NAME = "Local\\IBD-SQLAnywhere-Supervisor"
_LOCK_NAME_RE = re.compile(r"^Local\\IBD-[A-Za-z0-9._-]{1,96}$")
_LOCK_GUARD = threading.Lock()
_ACTIVE_LOCKS = set()
_MAIN_LOCK_CTX = threading.local()
_MUTEX_WINDLL = getattr(ctypes, "WinDLL", None)


class ConcurrentExecutionError(RuntimeError):
    """Indica recusa fail-closed por execução concorrente ativa do supervisor."""


def _validate_lock_name(name):
    if type(name) is not str or not name.isascii() or not _LOCK_NAME_RE.fullmatch(name):
        raise ValueError("nome de trava inválido")
    return name


def _validate_memory_limit_bytes(value):
    if (type(value) is not int
            or not MIN_JOB_MEMORY_BYTES <= value <= MAX_JOB_MEMORY_BYTES
            or value % (1024 * 1024) != 0):
        raise ValueError("limite de memória inválido")
    return value


def _parse_memory_limit_mb(raw):
    if type(raw) is not str or not raw.isascii() or not raw.isdecimal() or len(raw) > 5 or str(int(raw)) != raw:
        raise ValueError("limite de memória inválido")
    mb = int(raw)
    if not MIN_JOB_MEMORY_MB <= mb <= MAX_JOB_MEMORY_MB:
        raise ValueError("limite de memória inválido")
    return mb * 1024 * 1024


def _parse_pass_interval(raw):
    if type(raw) is str:
        if not raw.isascii() or re.fullmatch(r"\d{1,2}(?:\.\d{1,3})?", raw) is None:
            raise ValueError("intervalo entre passadas inválido")
        value = float(raw)
    elif type(raw) in (int, float):
        value = float(raw)
    else:
        raise ValueError("intervalo entre passadas inválido")
    if not math.isfinite(value) or not 0.0 <= value <= 60.0:
        raise ValueError("intervalo entre passadas inválido")
    return value


class BasicLimit(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]


class IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in
                ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount", "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class ExtendedLimit(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", BasicLimit), ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


class Accounting(ctypes.Structure):
    _fields_ = [(name, ctypes.c_longlong) for name in
                ("TotalUserTime", "TotalKernelTime", "ThisPeriodTotalUserTime", "ThisPeriodTotalKernelTime")] + [
                    ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                    ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD)]


class ThreadEntry(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ThreadID", wintypes.DWORD), ("th32OwnerProcessID", wintypes.DWORD),
                ("tpBasePri", wintypes.LONG), ("tpDeltaPri", wintypes.LONG),
                ("dwFlags", wintypes.DWORD)]


def _resume_primary_thread(process):
    """Identifica a única thread do processo ainda suspenso e a retoma uma vez."""
    api = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=0x00000800)
    api.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    api.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    api.Thread32First.argtypes = (wintypes.HANDLE, ctypes.POINTER(ThreadEntry))
    api.Thread32First.restype = wintypes.BOOL
    api.Thread32Next.argtypes = (wintypes.HANDLE, ctypes.POINTER(ThreadEntry))
    api.Thread32Next.restype = wintypes.BOOL
    api.OpenThread.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    api.OpenThread.restype = wintypes.HANDLE
    api.GetProcessIdOfThread.argtypes = (wintypes.HANDLE,)
    api.GetProcessIdOfThread.restype = wintypes.DWORD
    api.ResumeThread.argtypes = (wintypes.HANDLE,)
    api.ResumeThread.restype = wintypes.DWORD
    api.CloseHandle.argtypes = (wintypes.HANDLE,)
    api.CloseHandle.restype = wintypes.BOOL
    snap = api.CreateToolhelp32Snapshot(0x4, 0)
    if snap in (None, ctypes.c_void_p(-1).value):
        raise RuntimeError("thread não identificada")
    try:
        entry = ThreadEntry()
        entry.dwSize = ctypes.sizeof(entry)
        ids = []
        ok = api.Thread32First(snap, ctypes.byref(entry))
        while ok:
            if entry.th32OwnerProcessID == process.pid:
                ids.append(entry.th32ThreadID)
            ok = api.Thread32Next(snap, ctypes.byref(entry))
        if ctypes.get_last_error() != 18 or len(ids) != 1 or process.poll() is not None:
            raise RuntimeError("thread não identificada")
        handle = api.OpenThread(0x0002 | 0x0800, False, ids[0])
        if not handle:
            raise RuntimeError("thread não acessível")
        try:
            if api.GetProcessIdOfThread(handle) != process.pid or process.poll() is not None:
                raise RuntimeError("identidade da thread divergente")
            if api.ResumeThread(handle) != 1:
                raise RuntimeError("retomada não confirmada")
        finally:
            if not api.CloseHandle(handle):
                raise RuntimeError("fechamento de thread não confirmado")
    finally:
        if not api.CloseHandle(snap):
            raise RuntimeError("fechamento de snapshot não confirmado")


def _hidden_console_ready():
    if os.name != "nt" or sys.stdin is not sys.__stdin__ or not sys.stdin.isatty():
        return False
    try:
        api = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=0x00000800)
        api.GetStdHandle.argtypes = (wintypes.DWORD,)
        api.GetStdHandle.restype = wintypes.HANDLE
        api.GetConsoleMode.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        api.GetConsoleMode.restype = wintypes.BOOL
        for ident in (-10, -11):  # Entrada e saída de console reais.
            handle = api.GetStdHandle(ident & 0xffffffff)
            mode = wintypes.DWORD()
            if not handle or handle == ctypes.c_void_p(-1).value or not api.GetConsoleMode(handle, ctypes.byref(mode)):
                return False
        return True
    except Exception:
        return False


class OutputLimitExceededError(ValueError):
    """Excesso de saída no pipe stdout/stderr do worker."""


class CommunicationFailureError(OSError):
    """Falha de comunicação ou leitura/escrita incompleta nos pipes do worker."""


def _exchange(process, payload, deadline):
    """Lê pipes progressivamente, com buffers limitados para ambos os fluxos."""
    streams = {"stdout": bytearray(), "stderr": bytearray()}
    overflow = threading.Event()
    failed = threading.Event()

    def read(name):
        try:
            stream = getattr(process, name)
            while True:
                chunk = os.read(stream.fileno(), 4096)
                if not chunk:
                    return
                buffer = streams[name]
                if len(buffer) + len(chunk) > MAX_OUTPUT:
                    overflow.set()
                    return
                buffer.extend(chunk)
        except (OSError, ValueError):
            failed.set()

    def write():
        try:
            process.stdin.write(payload)
            process.stdin.close()
        except (OSError, ValueError):
            failed.set()

    readers = [threading.Thread(target=read, args=(name,), daemon=True) for name in streams]
    writer = threading.Thread(target=write, daemon=True)
    for thread in (*readers, writer):
        thread.start()
    while process.poll() is None:
        if overflow.is_set():
            raise OutputLimitExceededError("saída excedida")
        if failed.is_set():
            raise CommunicationFailureError("falha de pipe")
        if time.monotonic() >= deadline:
            raise subprocess.TimeoutExpired("worker", 0)
        time.sleep(0.01)
    for thread in (*readers, writer):
        thread.join(timeout=max(0, min(0.5, deadline - time.monotonic())))
    if overflow.is_set():
        raise OutputLimitExceededError("saída excedida")
    if failed.is_set() or any(t.is_alive() for t in (*readers, writer)):
        raise CommunicationFailureError("saída incompleta")
    return bytes(streams["stdout"])


class Job:
    def __init__(self, *, memory_limit_bytes=None):
        if memory_limit_bytes is not None:
            _validate_memory_limit_bytes(memory_limit_bytes)
        if os.name != "nt":
            raise RuntimeError("supervisão Windows indisponível")
        self.api = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=0x00000800)
        api = self.api
        api.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        api.CreateJobObjectW.restype = wintypes.HANDLE
        api.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        api.SetInformationJobObject.restype = wintypes.BOOL
        api.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        api.AssignProcessToJobObject.restype = wintypes.BOOL
        api.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
        api.TerminateJobObject.restype = wintypes.BOOL
        api.QueryInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p)
        api.QueryInformationJobObject.restype = wintypes.BOOL
        api.CloseHandle.argtypes = (wintypes.HANDLE,)
        api.CloseHandle.restype = wintypes.BOOL
        self.handle = api.CreateJobObjectW(None, None)
        if not self.handle:
            raise RuntimeError("job indisponível")
        limits = ExtendedLimit()
        flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if memory_limit_bytes is not None:
            flags |= JOB_OBJECT_LIMIT_JOB_MEMORY
            limits.JobMemoryLimit = memory_limit_bytes
        limits.BasicLimitInformation.LimitFlags = flags
        if not api.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            api.CloseHandle(self.handle)
            self.handle = None
            raise RuntimeError("job não configurado")
        if memory_limit_bytes is not None:
            applied = ExtendedLimit()
            if (not api.QueryInformationJobObject(self.handle, 9, ctypes.byref(applied), ctypes.sizeof(applied), None)
                    or (applied.BasicLimitInformation.LimitFlags & flags) != flags
                    or applied.JobMemoryLimit != memory_limit_bytes):
                api.CloseHandle(self.handle)
                self.handle = None
                raise RuntimeError("limite de memória do job não confirmado")

    def assign(self, process):
        if not self.api.AssignProcessToJobObject(self.handle, wintypes.HANDLE(int(process._handle))):
            raise RuntimeError("processo fora do job")

    def memory_limit(self):
        info = ExtendedLimit()
        if not self.api.QueryInformationJobObject(self.handle, 9, ctypes.byref(info), ctypes.sizeof(info), None):
            raise RuntimeError("limites do job indisponíveis")
        if not (info.BasicLimitInformation.LimitFlags & JOB_OBJECT_LIMIT_JOB_MEMORY):
            return None
        return int(info.JobMemoryLimit)

    def counts(self):
        info = Accounting()
        if not self.api.QueryInformationJobObject(self.handle, 1, ctypes.byref(info), ctypes.sizeof(info), None):
            raise RuntimeError("estado do job indisponível")
        return info.TotalProcesses, info.ActiveProcesses

    def terminate(self):
        if not self.api.TerminateJobObject(self.handle, 1):
            raise RuntimeError("encerramento não confirmado")

    def close(self):
        if self.handle and not self.api.CloseHandle(self.handle):
            raise RuntimeError("fechamento não confirmado")
        self.handle = None


class SingleExecutionLock:
    """Trava cooperativa de execução única (in-process + mutex Windows cross-process)."""

    def __init__(self, name=DEFAULT_LOCK_NAME):
        self.name = _validate_lock_name(name)
        self.api = None
        self.handle = None
        self._acquired = False

    def acquire(self):
        if self._acquired:
            raise ConcurrentExecutionError("execucao_concorrente")
        with _LOCK_GUARD:
            if self.name in _ACTIVE_LOCKS:
                raise ConcurrentExecutionError("execucao_concorrente")
            _ACTIVE_LOCKS.add(self.name)
        try:
            if os.name == "nt":
                if _MUTEX_WINDLL is None:
                    raise RuntimeError("trava indisponível")
                api = _MUTEX_WINDLL("kernel32.dll", use_last_error=True, winmode=0x00000800)
                api.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
                api.CreateMutexW.restype = wintypes.HANDLE
                api.CloseHandle.argtypes = (wintypes.HANDLE,)
                api.CloseHandle.restype = wintypes.BOOL
                ctypes.set_last_error(0)
                handle = api.CreateMutexW(None, False, self.name)
                err = ctypes.get_last_error()
                if not handle:
                    raise RuntimeError("trava indisponível")
                if err == ERROR_ALREADY_EXISTS:
                    api.CloseHandle(handle)
                    raise ConcurrentExecutionError("execucao_concorrente")
                self.api = api
                self.handle = handle
            self._acquired = True
            return self
        except BaseException:
            with _LOCK_GUARD:
                _ACTIVE_LOCKS.discard(self.name)
            raise

    def release(self):
        if not self._acquired:
            return
        close_error = False
        try:
            if self.handle is not None and self.api is not None:
                if not self.api.CloseHandle(self.handle):
                    close_error = True
        finally:
            self.handle = None
            self.api = None
            self._acquired = False
            with _LOCK_GUARD:
                _ACTIVE_LOCKS.discard(self.name)
        if close_error:
            raise RuntimeError("liberação de trava não confirmada")

    def __enter__(self):
        return self.acquire()

    def __exit__(self, exc_type, exc, tb):
        self.release()
        return False


def supervise(command, payload, timeout, *, job_factory=Job, popen=subprocess.Popen,
              resume=_resume_primary_thread, exchange=_exchange, memory_limit_bytes=None,
              lock_name=DEFAULT_LOCK_NAME, lock_factory=SingleExecutionLock):
    """Cria o worker suspenso, associa ao Job e somente então o retoma."""
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 1 <= timeout <= 600:
        raise ValueError("limite inválido")
    if not isinstance(payload, bytes) or len(payload) > MAX_INPUT:
        raise ValueError("entrada inválida")
    if memory_limit_bytes is not None:
        _validate_memory_limit_bytes(memory_limit_bytes)
    _validate_lock_name(lock_name)
    job, process, assigned, lock = None, None, False, None
    deadline = time.monotonic() + timeout
    outcome = {"status": "INCONCLUSIVO", "motivo": "falha_supervisao", "total_processos": None, "limpeza_confirmada": False}
    try:
        if not (lock_factory is SingleExecutionLock and getattr(_MAIN_LOCK_CTX, "held", None) == lock_name):
            lock = lock_factory(lock_name)
            lock.acquire()
        job = job_factory() if memory_limit_bytes is None else job_factory(memory_limit_bytes=memory_limit_bytes)
        process = popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        shell=False, creationflags=CREATE_SUSPENDED | getattr(subprocess, "CREATE_NO_WINDOW", 0))
        job.assign(process)
        assigned = True
        if deadline - time.monotonic() <= 0:
            outcome["motivo"] = "timeout"
            raise subprocess.TimeoutExpired(command, timeout)
        resume(process)
        try:
            if deadline - time.monotonic() <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            stdout = exchange(process, payload, deadline)
        except subprocess.TimeoutExpired:
            outcome["motivo"] = "timeout"
        except KeyboardInterrupt:
            outcome["motivo"] = "cancelado"
        except OutputLimitExceededError:
            outcome["motivo"] = "processo_ou_saida_invalida"
            outcome["detalhe"] = "excesso_de_saida"
        except (CommunicationFailureError, OSError, ValueError):
            outcome["motivo"] = "processo_ou_saida_invalida"
            outcome["detalhe"] = "falha_comunicacao"
        else:
            if len(stdout) > MAX_OUTPUT:
                outcome["motivo"] = "processo_ou_saida_invalida"
                outcome["detalhe"] = "excesso_de_saida"
            elif process.returncode not in (0, 1, 2):
                outcome["motivo"] = "processo_ou_saida_invalida"
                outcome["detalhe"] = "encerramento_anormal_worker"
            else:
                outcome.update(motivo="concluido", exit_code=process.returncode, output=stdout)
    except ConcurrentExecutionError:
        outcome["motivo"] = "execucao_concorrente"
    except subprocess.TimeoutExpired:
        outcome["motivo"] = "timeout"
    except Exception:
        outcome["motivo"] = "falha_supervisao"
    finally:
        if job is not None:
            try:
                total, active = job.counts()
                outcome["total_processos"] = total
                if active and outcome["motivo"] == "concluido" and process is not None and process.poll() is not None:
                    # A contabilização do Job pode atualizar logo após o término do worker.
                    grace = time.monotonic() + 0.5
                    while active and time.monotonic() < grace:
                        time.sleep(0.01)
                        _, active = job.counts()
                if active:
                    if outcome["motivo"] == "concluido":
                        outcome["motivo"] = "auxiliares_ativos"
                        outcome.pop("output", None)
                    job.terminate()
                deadline = time.monotonic() + 5
                while job.counts()[1] and time.monotonic() < deadline:
                    time.sleep(0.02)
                outcome["limpeza_confirmada"] = job.counts()[1] == 0
            except Exception:
                outcome["limpeza_confirmada"] = False
            try:
                job.close()
            except Exception:
                outcome["limpeza_confirmada"] = False
        if process is not None:
            try:
                if not assigned and process.poll() is None:
                    process.kill()  # Processo ainda suspenso e não associado.
                process.wait(timeout=5)
            except Exception:
                outcome["limpeza_confirmada"] = False
            for pipe in (process.stdin, process.stdout, process.stderr):
                try:
                    if pipe is not None:
                        pipe.close()
                except Exception:
                    outcome["limpeza_confirmada"] = False
            try:
                handle = getattr(process, "_handle", None)
                if handle is not None and hasattr(handle, "Close"):
                    handle.Close()
            except Exception:
                outcome["limpeza_confirmada"] = False
        if job is None and process is None:
            outcome["limpeza_confirmada"] = True
        if lock is not None:
            try:
                lock.release()
            except Exception:
                outcome["limpeza_confirmada"] = False
        if not outcome["limpeza_confirmada"]:
            outcome.pop("output", None)
            outcome["motivo"] = "limpeza_nao_confirmada"
    return outcome


def _load_verifier():
    spec = importlib.util.spec_from_file_location("ibd_metadata_verifier", VERIFIER)
    if spec is None or spec.loader is None:
        raise ValueError("verificador indisponível")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_semantic():
    spec = importlib.util.spec_from_file_location("ibd_semantic_verifier", SEMANTIC)
    if spec is None or spec.loader is None:
        raise ValueError("verificador indisponível")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_companies():
    spec = importlib.util.spec_from_file_location("ibd_companies", COMPANIES)
    if spec is None or spec.loader is None:
        raise ValueError("verificador indisponível")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_candidates():
    spec = importlib.util.spec_from_file_location("ibd_candidates", CANDIDATES)
    if spec is None or spec.loader is None:
        raise ValueError("coletor indisponível")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_company_relation():
    spec = importlib.util.spec_from_file_location("ibd_company_relation", COMPANY_RELATION)
    if spec is None or spec.loader is None:
        raise ValueError("coletor indisponível")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_company_functional():
    spec = importlib.util.spec_from_file_location("ibd_company_functional", COMPANY_FUNCTIONAL)
    if spec is None or spec.loader is None:
        raise ValueError("coletor indisponível")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_vacation_diagnostic():
    spec = importlib.util.spec_from_file_location("ibd_vacation_diagnostic", VACATION_DIAGNOSTIC)
    if spec is None or spec.loader is None:
        raise ValueError("coletor indisponivel")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_ferias_homologacao():
    spec = importlib.util.spec_from_file_location("ibd_ferias_homologacao", FERIAS_HOMOLOGACAO)
    if spec is None or spec.loader is None:
        raise ValueError("coletor indisponivel")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_snapshot_preflight():
    spec = importlib.util.spec_from_file_location("ibd_snapshot_preflight", SNAPSHOT_PREFLIGHT)
    if spec is None or spec.loader is None:
        raise ValueError("coletor indisponivel")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_aso_discovery():
    spec = importlib.util.spec_from_file_location("ibd_aso_discovery", ASO_DISCOVERY)
    if spec is None or spec.loader is None:
        raise ValueError("coletor indisponivel")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_aso_detail():
    spec = importlib.util.spec_from_file_location("ibd_aso_detail", ASO_DETAIL)
    if spec is None or spec.loader is None:
        raise ValueError("coletor indisponivel")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_aso_sources():
    spec = importlib.util.spec_from_file_location("ibd_aso_sources", ASO_SOURCES)
    if spec is None or spec.loader is None:
        raise ValueError("coletor indisponivel")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_isolated_core():
    source = str(Path(__file__).resolve().parents[1] / "src")
    if source not in sys.path:
        sys.path.insert(0, source)
    spec = importlib.util.spec_from_file_location("ibd_isolated_extraction", ISOLATED)
    if spec is None or spec.loader is None:
        raise ValueError("núcleo indisponível")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_private_snapshot():
    source = str(Path(__file__).resolve().parents[1] / "src")
    if source not in sys.path:
        sys.path.insert(0, source)
    spec = importlib.util.spec_from_file_location("ibd_private_snapshot", PRIVATE_SNAPSHOT)
    if spec is None or spec.loader is None:
        raise ValueError("custódia indisponível")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_private_sqlite():
    spec = importlib.util.spec_from_file_location("ibd_private_sqlite", PRIVATE_SQLITE)
    if spec is None or spec.loader is None:
        raise ValueError("custódia indisponível")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _operational_directories():
    root = Path(__file__).resolve().parents[1]
    configured = [root]
    for name in ("IBD_SNAPSHOT_OUTPUT_DIR", "IBD_RECEIVER_STATE_DIR"):
        value = os.environ.get(name)
        if value:
            configured.append(Path(value))
    return tuple(configured)


def _divergence_inputs(company, first, second):
    functional = _load_company_functional()
    number, day1 = functional.inputs(company, first)
    other, day2 = functional.inputs(company, second)
    if number != other or day1 > day2:
        raise ValueError('Parâmetros inválidos')
    return number, day1.isoformat(), day2.isoformat()


def _load_functional_divergence():
    spec = importlib.util.spec_from_file_location('ibd_functional_divergence', Path(__file__).with_name('diagnose_functional_divergence.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _dispatch_functional_divergence(connection, verifier, *, company, first, second):
    """Despacho injetável; não estabelece conexão nem altera o bloqueio operacional."""
    evidence = verifier.collect(connection)
    required = {'geempre': ('codi_emp',), 'fofiliais': ('codi_emp', 'i_filiais'),
                'foempregados': ('codi_emp', 'i_empregados', 'i_filiais', 'admissao'),
                'foafastamentos': ('codi_emp', 'i_empregados', 'i_afastamentos', 'data_real', 'data_fim'),
                'foferias_aquisitivos': ('codi_emp', 'i_empregados', 'i_ferias_aquisitivos', 'situacao', 'dias_gozados')}
    for table, columns in required.items():
        entry = evidence['tabelas'][table]
        if entry.get('estado') != 'CONFIRMADO' or any(entry['colunas'][c].get('estado') != 'CONFIRMADO' for c in columns):
            raise ValueError('Metadados insuficientes')
        if table != 'foafastamentos' and entry.get('chave_primaria_candidata') != 'CONFIRMADO':
            raise ValueError('Chave não confirmada')
    if any(evidence['relacionamentos'].get(name) != 'CONFIRMADO' for name in ('empregado_filial', 'afastamento_empregado', 'ferias_empregado')):
        raise ValueError('Relacionamento não confirmado')
    diagnostic = _load_functional_divergence()
    report = diagnostic.collect(connection, company=company, first=first, second=second)
    return diagnostic.validate(report, company=company, first=first, second=second)


def _validate_functional_divergence_output(report, *, company, first, second):
    return _load_functional_divergence().validate(report, company=company, first=first, second=second)


def _serialize_functional_divergence(report, *, company, first, second):
    diagnostic = _load_functional_divergence()
    diagnostic.validate(report, company=company, first=first, second=second)
    payload = json.dumps(report, ensure_ascii=True, sort_keys=True, allow_nan=False).encode('utf-8')
    if len(payload) + 2 > diagnostic.MAX_OUTPUT or len(payload) + 2 > MAX_OUTPUT:
        raise ValueError('Saída inválida')
    return payload + b'\r\n'


def _decode_functional_divergence(payload, *, company, first, second):
    diagnostic = _load_functional_divergence()
    if type(payload) is not bytes or len(payload) > diagnostic.MAX_OUTPUT or len(payload) > MAX_OUTPUT or not payload.endswith(b'\r\n'):
        raise ValueError('Saída inválida')
    try:
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError('Campo duplicado')
                result[key] = value
            return result
        report = json.loads(payload.decode('utf-8'), object_pairs_hook=unique_pairs)
    except (ValueError, UnicodeError):
        raise ValueError('Saída inválida') from None
    return diagnostic.validate(report, company=company, first=first, second=second)


def _run_functional_divergence(verifier, connect, values, *, company, first, second):
    try:
        report = verifier.run_shmem(connect, **values, _collector=lambda connection: _dispatch_functional_divergence(
            connection, verifier, company=company, first=first, second=second))
    except verifier.ShmemFailure:
        raise
    except Exception:
        raise verifier.ShmemFailure('preparacao_inicial_falhou') from None
    return _validate_functional_divergence_output(report, company=company, first=first, second=second)


def _worker():
    stage = "entrada_invalida"
    mode = None
    odbc_diagnostic = [None]
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            raise ValueError("entrada inválida")
        values = json.loads(raw)
        if type(values) is not dict or any(type(v) is not str for v in values.values()):
            raise ValueError("entrada inválida")
        mode = values.pop("mode", "tls")
        if mode == 'diagnosticar-divergencia-funcional':
            if set(values) != set(SHMEM_FIELDS + ('empresa', 'data_base', 'segunda_data_base')):
                raise ValueError('entrada inválida')
            _divergence_inputs(values['empresa'], values['data_base'], values['segunda_data_base'])
            print(json.dumps({'status': 'INCONCLUSIVO', 'motivo': 'modo_bloqueado'}))
            return 2
        expected = SHMEM_FIELDS if mode in ("diagnosticar-relacionamento", "verificar-snapshot", "descobrir-metadados-aso", "listar-candidatos-aso", "detalhar-candidatos-aso") else (SHMEM_FIELDS + ("apos", "data_base")) if mode == "selecionar-candidatas" else (SHMEM_FIELDS + ("empresa", "data_base")) if mode in ("semantico", "diagnosticar-empresa", "diagnosticar-ferias", "diagnosticar-ferias-homologacao", "diagnosticar-fontes-aso") else (
            SHMEM_FIELDS + ("apos",)) if mode == "listar-empresas" else (
            ISOLATED_FIELDS if mode == "extracao-isolada" else SHMEM_FIELDS if mode == "shmem" else FIELDS)
        if mode == "extracao-isolada" and ("snapshot_version" in values or "fonte_aso" in values):
            expected = expected + ("snapshot_version", "fonte_aso")
        if mode == "extracao-isolada" and "retorno_identificador" in values:
            expected = expected + ("retorno_identificador",)
        if mode == "extracao-isolada" and "intervalo_passadas" in values:
            expected = expected + ("intervalo_passadas",)
        if mode == "extracao-isolada" and "isolar_falhas_empresa" in values:
            expected = expected + ("isolar_falhas_empresa",)
        if mode not in ("tls", "shmem", "semantico", "listar-empresas", "extracao-isolada", "selecionar-candidatas", "diagnosticar-relacionamento", "diagnosticar-empresa", "diagnosticar-ferias", "diagnosticar-ferias-homologacao", "verificar-snapshot", "descobrir-metadados-aso", "listar-candidatos-aso", "detalhar-candidatos-aso", "diagnosticar-fontes-aso") or set(values) != set(expected):
            raise ValueError("entrada inválida")
        if mode == "diagnosticar-fontes-aso":
            sources = _load_aso_sources()
            sources.inputs(values.pop("empresa"), values.pop("data_base"))
        elif mode == "diagnosticar-ferias-homologacao":
            ferias_homologacao = _load_ferias_homologacao()
            company, day = ferias_homologacao.inputs(values.pop("empresa"), values.pop("data_base"))
        elif mode in ("diagnosticar-empresa", "diagnosticar-ferias"):
            functional = _load_company_functional()
            company, day = functional.inputs(values.pop("empresa"), values.pop("data_base"))
        elif mode == "diagnosticar-relacionamento":
            relation = _load_company_relation()
        elif mode == "selecionar-candidatas":
            candidates = _load_candidates()
            raw_after = values.pop("apos")
            if not raw_after.isascii() or not raw_after.isdecimal() or len(raw_after) > 10 or str(int(raw_after)) != raw_after:
                raise ValueError("cursor inválido")
            after, day = candidates.inputs(int(raw_after), values.pop("data_base"))
        elif mode == "semantico":
            semantic = _load_semantic()
            company, day = semantic.inputs(values.pop("empresa"), values.pop("data_base"))
        elif mode == "listar-empresas":
            companies = _load_companies()
            after = companies.parse_after(values.pop("apos"))
        elif mode == "extracao-isolada":
            return_identifier = values.pop('retorno_identificador', 'no')
            if return_identifier not in ('yes', 'no'):
                raise ValueError('retorno inválido')
            isolate_failures = values.pop("isolar_falhas_empresa", "no")
            if isolate_failures not in ("yes", "no"):
                raise ValueError("isolamento por empresa inválido")
            raw_interval = values.pop("intervalo_passadas", 1.0)
            pass_interval = _parse_pass_interval(raw_interval)
            reference_date = _isolated_reference_date(values.pop("data_base"))
            isolated_version, isolated_source = "1", None
            if "snapshot_version" in values:
                isolated_version = values.pop("snapshot_version")
                isolated_source = values.pop("fonte_aso")
                if not ((isolated_version == "1" and isolated_source == "atestados_ocupacionais") or (isolated_version == "3" and isolated_source in ("atestados_ocupacionais", "monitoramento_saude"))):
                    raise ValueError("Versão ou fonte indisponível")
            isolated = _load_isolated_core()
            private = _load_private_snapshot()
            if values.pop("contrato") != "json-v" + isolated_version:
                raise ValueError("contrato inválido")
            scope_value = json.loads(values.pop("empresas"))
            scope = isolated.executable_extraction_scope(scope_value)
            destination = values.pop("destino")
            operator_sid = private._current_sid(*private._api())
            operational_dirs = _operational_directories()
            private.validate_private_directory(
                destination, operator_sid=operator_sid, operational_dirs=operational_dirs,
            )
        stage = "dependencia_indisponivel"
        import pyodbc
        stage = "verificador_indisponivel"
        verifier = _load_verifier()
        stage = "antes_da_conexao"
        def connect(*args, **kwargs):
            nonlocal stage
            stage = "tentativa_de_conexao"
            connection = pyodbc.connect(*args, **kwargs)
            stage = "apos_retorno_da_conexao"
            return connection
        if mode == "extracao-isolada":
            version_options = {"snapshot_version": 3, "fonte_aso": isolated_source} if isolated_version == "3" else {}
            snapshot = isolated.extract_after_guard(
                verifier, connect, companies=scope, reference_date=reference_date,
                pass_interval_seconds=pass_interval, **version_options, **values,
                **({"isolate_company_failures": True} if isolate_failures == "yes" else {}),
            )
            stage = "snapshot_v1_invalido"
            payload = isolated.encode_snapshot(snapshot, **({"snapshot_version": 3} if isolated_version == "3" else {}))
            stage = "gravacao_privada_falhou"
            storage = _load_private_sqlite()
            identifier = storage.write_private_snapshot(
                destination, payload, operator_sid=operator_sid,
                operational_dirs=operational_dirs, **({"allow_v3": True} if isolated_version == "3" else {}),
            )
            confirmed = storage.read_private_snapshot(
                destination, identifier, operator_sid=operator_sid,
                operational_dirs=operational_dirs, **({"allow_v3": True} if isolated_version == "3" else {}),
            )
            if confirmed != snapshot:
                raise ValueError("Snapshot divergente")
            result = {"status": "CONCLUIDO", "codigo": "snapshot_v" + isolated_version + "_gravado"}
            if return_identifier == 'yes':
                from uuid import UUID
                if type(identifier) is not str or str(UUID(identifier)) != identifier or identifier != snapshot['snapshot_id']:
                    raise ValueError('Identificador divergente')
                result['snapshot_id'] = identifier
            if isolate_failures == "yes":
                published = sorted(row["codi_emp"] for row in snapshot["companies"])
                result["empresas"] = published
                result["omitidas"] = sorted(set(scope) - set(published))
            print(json.dumps(result))
            return 0
        if mode == "diagnosticar-fontes-aso":
            failure = [None]
            def collect_aso(connection):
                return sources.collect(connection, on_failure=lambda code: failure.__setitem__(0, code),
                                       on_sql_error=lambda error: odbc_diagnostic.__setitem__(0, _aso_odbc_diagnostic(error, pyodbc)))
            try:
                report = verifier.run_shmem(connect, **values, _collector=collect_aso)
            except Exception as error:
                if (type(error) is verifier.ShmemFailure and error.code == "consulta_metadados_falhou"
                        and failure[0] in ASO_STAGE_FAILURES):
                    raise verifier.ShmemFailure(failure[0], error.cleanup) from None
                raise
            stage = "aso_contrato_falhou"
            sources.validate(report)
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if mode == "detalhar-candidatos-aso":
            detail = _load_aso_detail()
            report = verifier.run_shmem(connect, **values, _collector=detail.collect)
            detail.validate(report)
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if mode == "listar-candidatos-aso":
            discovery = _load_aso_discovery()
            report = verifier.run_shmem(connect, **values, _collector=discovery.collect_inventory)
            discovery.validate_inventory(report)
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if mode == "descobrir-metadados-aso":
            discovery = _load_aso_discovery()
            report = verifier.run_shmem(connect, **values, _collector=discovery.collect)
            discovery.validate(report)
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if mode == "verificar-snapshot":
            preflight = _load_snapshot_preflight()
            report = verifier.run_shmem(connect, **values, _collector=preflight.collect)
            preflight.validate(report)
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if mode == "diagnosticar-ferias-homologacao":
            report = verifier.run_shmem(
                connect,
                **values,
                _collector=lambda connection: ferias_homologacao.collect_ferias_metadata(
                    connection, company=company, reference_date=day.isoformat()
                ),
            )
            ferias_homologacao.validate(report, company, day.isoformat())
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if mode == "diagnosticar-ferias":
            diagnostic = _load_vacation_diagnostic()
            report = verifier.run_shmem(connect, **values, _collector=lambda connection: diagnostic.collect(connection, verifier, functional, company=company, day=day))
            diagnostic.validate(report, company, day, functional)
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if mode == "diagnosticar-empresa":
            report = verifier.run_shmem(connect, **values, _collector=lambda connection: functional.collect(connection, verifier, company=company, day=day))
            functional.validate(report, company, day)
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if mode == "diagnosticar-relacionamento":
            report = verifier.run_shmem(connect, **values, _collector=lambda connection: relation.collect(connection, verifier))
            relation.validate(report)
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if mode == "selecionar-candidatas":
            report = verifier.run_shmem(connect, **values, _collector=lambda connection: candidates.collect(connection, verifier, after=after, reference_date=day.isoformat()))
            candidates.validate(report, after)
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if mode == "semantico":
            report = verifier.run_shmem(connect, **values, _collector=lambda connection: semantic.collect(connection, verifier, company, day))
            semantic.validate(report)
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0 if semantic.validate(report) else 2
        if mode == "listar-empresas":
            report = verifier.run_shmem(connect, **values, _collector=lambda connection: companies.collect(connection, after))
            companies.validate(report, after)
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        report = (verifier.run_shmem if mode == "shmem" else verifier.run)(connect, **values)
        print(json.dumps(report, ensure_ascii=True, sort_keys=True))
        states = [row.get("estado") for row in report["tabelas"].values()]
        states += [col["estado"] for row in report["tabelas"].values() for col in row.get("colunas", {}).values()]
        states += ["INCONCLUSIVO" for row in report["tabelas"].values() for col in row.get("colunas", {}).values() if col.get("nulidade") == "INCONCLUSIVO"]
        states += [row.get("chave_primaria_candidata", "INCONCLUSIVO") for row in report["tabelas"].values()]
        states += list(report["relacionamentos"].values())
        return 1 if "DIVERGENTE" in states else (2 if "INCONCLUSIVO" in states else 0)
    except Exception as error:
        details = {"status": "INCONCLUSIVO", "motivo": stage}
        if stage == "antes_da_conexao" and mode in ("shmem", "semantico", "listar-empresas", "extracao-isolada", "selecionar-candidatas", "diagnosticar-relacionamento", "diagnosticar-empresa", "diagnosticar-ferias", "verificar-snapshot", "descobrir-metadados-aso", "listar-candidatos-aso", "detalhar-candidatos-aso", "diagnosticar-fontes-aso"):
            details["motivo"] = "preparacao_inicial_falhou"
            if type(error) is getattr(verifier, "ShmemFailure", None) and error.code in SHMEM_PRE_FAILURES:
                details["motivo"] = error.code
        if stage == "apos_retorno_da_conexao" and type(error) is getattr(verifier, "ShmemFailure", None):
            if (error.code in WORKER_FAILURES or (mode == "diagnosticar-fontes-aso" and error.code in ASO_STAGE_FAILURES)) and all(item in WORKER_CLEANUP_FAILURES for item in error.cleanup):
                details["motivo"] = error.code
                details["limpeza"] = list(error.cleanup)
        if (mode == "diagnosticar-fontes-aso" and details["motivo"] == "aso_execucao_sql_falhou"
                and odbc_diagnostic[0] is not None):
            details["odbc"] = odbc_diagnostic[0]
        if mode == "extracao-isolada":
            if stage == "apos_retorno_da_conexao":
                err_code = getattr(error, "code", None)
                err_cleanup = getattr(error, "cleanup", ())
                if type(err_code) is str and err_code in ISOLATED_FAILURES:
                    details["motivo"] = err_code
                    details.pop("limpeza", None)
                    if isinstance(err_cleanup, (tuple, list)) and err_cleanup:
                        details["limpeza"] = [item for item in err_cleanup if item in WORKER_CLEANUP_FAILURES]
                        if not details["limpeza"]:
                            details.pop("limpeza", None)
                else:
                    details["motivo"] = "extracao_falhou"
            elif stage not in ISOLATED_FAILURES:
                details["motivo"] = "gravacao_privada_falhou" if stage == "gravacao_privada_falhou" else stage
            if details["motivo"] not in ISOLATED_FAILURES:
                details["motivo"] = "entrada_invalida"
        print(json.dumps(details, ensure_ascii=True))
        return 2


def _validate_report(report, verifier):
    if type(report) is not dict or set(report) != {"tabelas", "relacionamentos"}:
        raise ValueError("resultado inválido")
    tables, relations = report["tabelas"], report["relacionamentos"]
    if type(tables) is not dict or set(tables) != set(verifier.EXPECTED) or type(relations) is not dict or set(relations) != set(verifier.RELATIONS):
        raise ValueError("resultado inválido")
    states = []
    known_types = set().union(*verifier.TYPE_FAMILIES.values()) | {"OUTRO_OU_DESCONHECIDO"}
    for name, row in tables.items():
        if type(row) is not dict or row.get("estado") not in {"CONFIRMADO", "INCONCLUSIVO"}:
            raise ValueError("resultado inválido")
        states.append(row["estado"])
        if row["estado"] == "INCONCLUSIVO":
            if set(row) != {"estado", "motivo"} or row["motivo"] not in {"tabela_nao_confirmada", "consulta_de_metadados_falhou"}:
                raise ValueError("resultado inválido")
            continue
        if set(row) != {"estado", "colunas", "chave_primaria_candidata"} or row["chave_primaria_candidata"] not in {"CONFIRMADO", "DIVERGENTE", "INCONCLUSIVO"}:
            raise ValueError("resultado inválido")
        states.append(row["chave_primaria_candidata"])
        columns = row["colunas"]
        if type(columns) is not dict or set(columns) != set(verifier.EXPECTED[name]):
            raise ValueError("resultado inválido")
        for field, col in columns.items():
            if type(col) is not dict or col.get("estado") not in {"CONFIRMADO", "DIVERGENTE", "INCONCLUSIVO"}:
                raise ValueError("resultado inválido")
            states.append(col["estado"])
            if set(col) == {"estado", "motivo"}:
                if col["estado"] != "INCONCLUSIVO" or col["motivo"] != "coluna_nao_observada":
                    raise ValueError("resultado inválido")
            elif (set(col) != {"estado", "tipo_esperado", "tipo_observado", "nulidade"}
                  or col["tipo_esperado"] != verifier.EXPECTED[name][field]
                  or col["tipo_observado"] not in known_types
                  or col["nulidade"] not in {"NAO_NULO", "NULO_PERMITIDO", "INCONCLUSIVO"}
                  or verifier._family(col["tipo_observado"], col["tipo_esperado"]) != col["estado"]):
                raise ValueError("resultado inválido")
            elif col["nulidade"] == "INCONCLUSIVO":
                states.append("INCONCLUSIVO")
    if any(value not in {"CONFIRMADO", "INCONCLUSIVO"} for value in relations.values()):
        raise ValueError("resultado inválido")
    states.extend(relations.values())
    return 1 if "DIVERGENTE" in states else (2 if "INCONCLUSIVO" in states else 0)


def _load_https_sender():
    spec = importlib.util.spec_from_file_location('private_https_sender', Path(__file__).with_name('send_private_https.py'))
    sender = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sender)
    return sender


def main(argv=None):
    parser = argparse.ArgumentParser(description="Supervisor SQL Anywhere 17 para metadados e extração isolada")
    parser.add_argument("--execucao-autorizada", action="store_true")
    parser.add_argument("--timeout", type=int, default=None, choices=range(1, 601), metavar="SEGUNDOS")
    parser.add_argument("--limite-memoria-mb", metavar="MIB")
    parser.add_argument("--modo", choices=("tls", "shmem", "semantico", "listar-empresas", "extracao-isolada", "selecionar-candidatas", "diagnosticar-relacionamento", "diagnosticar-empresa", "diagnosticar-ferias", "diagnosticar-ferias-homologacao", "verificar-snapshot", "descobrir-metadados-aso", "listar-candidatos-aso", "detalhar-candidatos-aso", "diagnosticar-fontes-aso", "diagnosticar-divergencia-funcional"), default="tls")
    parser.add_argument("--empresa", action="append")
    parser.add_argument("--data-base")
    parser.add_argument("--segunda-data-base")
    parser.add_argument("--apos")
    parser.add_argument("--contrato")
    parser.add_argument("--snapshot-version")
    parser.add_argument("--fonte-aso")
    parser.add_argument("--intervalo-passadas")
    parser.add_argument('--enviar-https', action='store_true')
    parser.add_argument('--https-url')
    parser.add_argument('--https-sender-id')
    parser.add_argument('--https-key-id')
    parser.add_argument('--https-ca-file')
    args = parser.parse_args(argv)
    if not args.execucao_autorizada or not _hidden_console_ready():
        print("INCONCLUSIVO: autorização, Windows ou terminal interativo não confirmados.")
        return 2
    execution_lock = None
    try:
        effective_timeout = (
            args.timeout
            if args.timeout is not None
            else (DEFAULT_FERIAS_HOMOLOGACAO_TIMEOUT_SECONDS if args.modo == "diagnosticar-ferias-homologacao" else 120)
        )
        effective_memory_mb = (
            args.limite_memoria_mb
            if args.limite_memoria_mb is not None
            else (str(DEFAULT_FERIAS_HOMOLOGACAO_MEMORY_MB) if args.modo == "diagnosticar-ferias-homologacao" else None)
        )
        memory_limit_bytes = (
            _parse_memory_limit_mb(effective_memory_mb)
            if effective_memory_mb is not None
            else None
        )
        if args.enviar_https:
            if (args.modo != 'extracao-isolada' or args.snapshot_version != '3'
                    or not args.https_url or not args.https_sender_id or not args.https_key_id):
                raise ValueError('configuração HTTPS inválida')
        elif any((args.https_url, args.https_sender_id, args.https_key_id, args.https_ca_file)):
            raise ValueError('configuração HTTPS inválida')
        if args.modo == 'diagnosticar-divergencia-funcional':
            if args.empresa is None or len(args.empresa) != 1 or any(x is not None for x in (args.apos, args.contrato, args.snapshot_version, args.fonte_aso)):
                raise ValueError('parâmetros inválidos')
            _divergence_inputs(args.empresa[0], args.data_base, args.segunda_data_base)
            print('INCONCLUSIVO: modo_bloqueado.')
            return 2
        if args.segunda_data_base is not None:
            raise ValueError('parâmetros inválidos')
        if args.modo != "extracao-isolada" and (args.snapshot_version is not None or args.fonte_aso is not None or args.intervalo_passadas is not None):
            raise ValueError("parâmetros inválidos")
        if args.modo == "diagnosticar-fontes-aso":
            if args.apos is not None or args.contrato is not None or args.empresa is None or len(args.empresa) != 1:
                raise ValueError("parametros invalidos")
            _load_aso_sources().inputs(args.empresa[0], args.data_base)
        elif args.modo == "diagnosticar-ferias-homologacao":
            if args.apos is not None or args.contrato is not None or args.empresa is None or len(args.empresa) != 1:
                raise ValueError("parâmetros inválidos")
            company, day = _load_ferias_homologacao().inputs(args.empresa[0], args.data_base)
        elif args.modo in ("diagnosticar-empresa", "diagnosticar-ferias"):
            if args.apos is not None or args.contrato is not None or args.empresa is None or len(args.empresa) != 1:
                raise ValueError("parâmetros inválidos")
            company, day = _load_company_functional().inputs(args.empresa[0], args.data_base)
        elif args.modo == "selecionar-candidatas":
            if args.empresa is not None or args.contrato is not None:
                raise ValueError("parâmetros inválidos")
            raw_after = args.apos if args.apos is not None else "0"
            if not raw_after.isascii() or not raw_after.isdecimal() or len(raw_after) > 10 or str(int(raw_after)) != raw_after:
                raise ValueError("cursor inválido")
            after, day = _load_candidates().inputs(int(raw_after), args.data_base)
        elif args.modo == "semantico":
            if args.apos is not None or args.contrato is not None or args.empresa is None or len(args.empresa) != 1:
                raise ValueError("parâmetros inválidos")
            _load_semantic().inputs(args.empresa[0], args.data_base)
        elif args.modo == "listar-empresas":
            if args.empresa is not None or args.data_base is not None or args.contrato is not None:
                raise ValueError("parâmetros inválidos")
            after = _load_companies().parse_after(args.apos if args.apos is not None else "-1")
        elif args.modo == "extracao-isolada":
            isolated_version = "1" if args.snapshot_version is None else args.snapshot_version
            if isolated_version == "3":
                if args.fonte_aso not in ("atestados_ocupacionais", "monitoramento_saude") or args.contrato != "json-v3":
                    raise ValueError("parâmetros inválidos")
            elif isolated_version != "1" or args.fonte_aso not in (None, "atestados_ocupacionais") or args.contrato != "json-v1":
                raise ValueError("parâmetros inválidos")
            if (args.empresa is None or not 1 <= len(args.empresa) <= 1000
                    or args.apos is not None):
                raise ValueError("parâmetros inválidos")
            reference_date = _isolated_reference_date(args.data_base)
            if any(not value.isascii() or not value.isdecimal() or int(value) <= 0 or str(int(value)) != value
                   for value in args.empresa) or len(set(args.empresa)) != len(args.empresa):
                raise ValueError("parâmetros inválidos")
            if args.intervalo_passadas is not None:
                _parse_pass_interval(args.intervalo_passadas)
        elif args.empresa is not None or args.data_base is not None or args.apos is not None or args.contrato is not None:
            raise ValueError("parâmetros inválidos")
        execution_lock = SingleExecutionLock(DEFAULT_LOCK_NAME).acquire()
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            fields = SHMEM_FIELDS if args.modo in ("shmem", "semantico", "listar-empresas", "extracao-isolada", "selecionar-candidatas", "diagnosticar-relacionamento", "diagnosticar-empresa", "diagnosticar-ferias", "diagnosticar-ferias-homologacao", "verificar-snapshot", "descobrir-metadados-aso", "listar-candidatos-aso", "detalhar-candidatos-aso", "diagnosticar-fontes-aso") else FIELDS
            values = {field: getpass.getpass(f"Informe {field} (entrada oculta): ") for field in fields}
            if args.modo == "diagnosticar-fontes-aso":
                values.update(mode=args.modo, empresa=args.empresa[0], data_base=args.data_base)
            elif args.modo in ("diagnosticar-empresa", "diagnosticar-ferias", "diagnosticar-ferias-homologacao"):
                values.update(mode=args.modo, empresa=str(company), data_base=day.isoformat())
            elif args.modo in ("verificar-snapshot", "descobrir-metadados-aso", "listar-candidatos-aso", "detalhar-candidatos-aso", "diagnosticar-fontes-aso"):
                values["mode"] = args.modo
            elif args.modo == "diagnosticar-relacionamento":
                values["mode"] = "diagnosticar-relacionamento"
            elif args.modo == "selecionar-candidatas":
                values.update(mode="selecionar-candidatas", apos=str(after), data_base=day.isoformat())
            elif args.modo == "shmem":
                values["mode"] = "shmem"
            elif args.modo == "semantico":
                values.update(mode="semantico", empresa=args.empresa, data_base=args.data_base)
            elif args.modo == "listar-empresas":
                values.update(mode="listar-empresas", apos=str(after))
            elif args.modo == "extracao-isolada":
                values.update(
                    mode="extracao-isolada", empresas=json.dumps([int(value) for value in args.empresa]),
                    contrato="json-v" + isolated_version, data_base=reference_date.isoformat(),
                    destino=getpass.getpass("Destino NTFS privado de homologação (entrada oculta): "),
                )
                if args.snapshot_version is not None or args.fonte_aso is not None:
                    values.update(snapshot_version=isolated_version, fonte_aso=args.fonte_aso or "atestados_ocupacionais")
                if args.intervalo_passadas is not None:
                    values["intervalo_passadas"] = str(_parse_pass_interval(args.intervalo_passadas))
                if args.enviar_https:
                    values['retorno_identificador'] = 'yes'
        payload = json.dumps(values, ensure_ascii=True).encode("ascii")
        _MAIN_LOCK_CTX.held = execution_lock.name
        try:
            if memory_limit_bytes is None:
                result = supervise([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--worker"], payload, effective_timeout)
            else:
                result = supervise([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--worker"], payload, effective_timeout,
                                   memory_limit_bytes=memory_limit_bytes)
        finally:
            _MAIN_LOCK_CTX.held = None
        if result["motivo"] != "concluido":
            reason = result["motivo"]
            if args.modo == "extracao-isolada" and reason not in SUPERVISOR_FAILURES:
                reason = "falha_supervisao"
            detail = result.get("detalhe")
            if detail in ("excesso_de_saida", "falha_comunicacao", "encerramento_anormal_worker"):
                print(f"INCONCLUSIVO: {reason} ({detail})")
            else:
                print("INCONCLUSIVO: " + reason)
            return 2
        # Não transmitir stderr nem saída arbitrária de um processo com falha.
        if result["exit_code"] not in (0, 1, 2) or not result.get("output"):
            print("INCONCLUSIVO: resultado indisponível.")
            return 2
        report = json.loads(result["output"])
        if args.modo == "extracao-isolada":
            if args.enviar_https and result['exit_code'] == 0:
                from uuid import UUID
                if (type(report) is not dict or set(report) != {'status', 'codigo', 'snapshot_id'}
                        or report['status'] != 'CONCLUIDO' or report['codigo'] != 'snapshot_v3_gravado'
                        or type(report['snapshot_id']) is not str
                        or str(UUID(report['snapshot_id'])) != report['snapshot_id']):
                    raise ValueError('resultado isolado inválido')
                sender = _load_https_sender()
                private = _load_private_snapshot()
                operator_sid = private._current_sid(*private._api())
                with warnings.catch_warnings():
                    warnings.simplefilter('error', getpass.GetPassWarning)
                    secret = bytes.fromhex(getpass.getpass('Chave HMAC hexadecimal (entrada oculta): '))
                sender.send_private(values['destino'], report['snapshot_id'], operational_dirs=_operational_directories(),
                                    operator_sid=operator_sid, url=args.https_url, sender_id=args.https_sender_id,
                                    key_id=args.https_key_id, secret=secret, companies=[int(x) for x in args.empresa],
                                    snapshot_version=3, fonte_aso=args.fonte_aso, cafile=args.https_ca_file)
                print('CONCLUIDO: publicação na inbox; importação não confirmada.')
                return 0
            if result["exit_code"] == 0 and type(report) is dict and report == {
                    "status": "CONCLUIDO", "codigo": "snapshot_v" + isolated_version + "_gravado"}:
                print("CONCLUIDO: snapshot_v" + isolated_version + "_gravado")
                return 0
            if (result["exit_code"] == 2 and type(report) is dict
                    and set(report) in ({"status", "motivo"}, {"status", "motivo", "limpeza"})
                    and report.get("status") == "INCONCLUSIVO"
                    and type(report.get("motivo")) is str and report["motivo"] in ISOLATED_FAILURES
                    and ("limpeza" not in report or (type(report["limpeza"]) is list
                         and len(report["limpeza"]) <= len(WORKER_CLEANUP_FAILURES)
                         and all(type(item) is str and item in WORKER_CLEANUP_FAILURES for item in report["limpeza"])
                         and len(set(report["limpeza"])) == len(report["limpeza"])) )):
                print("INCONCLUSIVO: " + report["motivo"] + ".")
                for item in report.get("limpeza", []):
                    print("INCONCLUSIVO: " + item + ".")
                return 2
            print("INCONCLUSIVO: resultado_isolado_invalido.")
            return 2
        if (result["exit_code"] == 2 and type(report) is dict
                and (set(report) in ({"status", "motivo"}, {"status", "motivo", "limpeza"}) or
                     (args.modo == "diagnosticar-fontes-aso" and report.get("motivo") == "aso_execucao_sql_falhou"
                      and set(report) in ({"status", "motivo", "odbc"}, {"status", "motivo", "limpeza", "odbc"})))
                and report["status"] == "INCONCLUSIVO"
                and ("odbc" not in report or (type(report["odbc"]) is dict and set(report["odbc"]) == {"sqlstate", "codigo_nativo"}
                     and type(report["odbc"]["sqlstate"]) is str and report["odbc"]["sqlstate"] in ASO_SQLSTATES | {"INDISPONIVEL"}
                     and report["odbc"]["codigo_nativo"] == "INDISPONIVEL"))
                and type(report["motivo"]) is str and (report["motivo"] in WORKER_FAILURES or
                    (args.modo == "diagnosticar-fontes-aso" and report["motivo"] in ASO_STAGE_FAILURES))
                and ("limpeza" not in report or (type(report["limpeza"]) is list
                     and len(report["limpeza"]) <= len(WORKER_CLEANUP_FAILURES)
                     and all(type(item) is str and item in WORKER_CLEANUP_FAILURES for item in report["limpeza"]) 
                     and len(set(report["limpeza"])) == len(report["limpeza"])) )):
            print("INCONCLUSIVO: " + report["motivo"] + ".")
            if "odbc" in report:
                print("SQLSTATE: " + report["odbc"]["sqlstate"] + "; CODIGO_NATIVO: INDISPONIVEL.")
            for item in report.get("limpeza", []):
                print("INCONCLUSIVO: " + item + ".")
            return 2
        if args.modo == "diagnosticar-fontes-aso":
            _load_aso_sources().validate(report)
            if result["exit_code"] != 0:
                raise ValueError("resultado invalido")
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if args.modo == "detalhar-candidatos-aso":
            _load_aso_detail().validate(report)
            if result["exit_code"] != 0:
                raise ValueError("resultado invalido")
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if args.modo == "listar-candidatos-aso":
            _load_aso_discovery().validate_inventory(report)
            if result["exit_code"] != 0:
                raise ValueError("resultado invalido")
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if args.modo == "descobrir-metadados-aso":
            _load_aso_discovery().validate(report)
            if result["exit_code"] != 0:
                raise ValueError("resultado invalido")
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if args.modo == "verificar-snapshot":
            _load_snapshot_preflight().validate(report)
            if result["exit_code"] != 0:
                raise ValueError("resultado invalido")
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if args.modo == "diagnosticar-ferias-homologacao":
            _load_ferias_homologacao().validate(report, company, day.isoformat())
            if result["exit_code"] != 0:
                raise ValueError("resultado invalido")
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if args.modo == "diagnosticar-ferias":
            _load_vacation_diagnostic().validate(report, company, day, _load_company_functional())
            if result["exit_code"] != 0:
                raise ValueError("resultado invalido")
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if args.modo == "diagnosticar-empresa":
            _load_company_functional().validate(report, company, day)
            if result['exit_code'] != 0:
                raise ValueError("resultado inválido")
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if args.modo == "diagnosticar-relacionamento":
            _load_company_relation().validate(report)
            if result['exit_code'] != 0:
                raise ValueError("resultado inválido")
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if args.modo == "selecionar-candidatas":
            _load_candidates().validate(report, after)
            if result["exit_code"] != 0:
                raise ValueError("resultado inválido")
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if args.modo == "semantico":
            ready = _load_semantic().validate(report)
            if result["exit_code"] != (0 if ready else 2):
                raise ValueError("resultado inválido")
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return result["exit_code"]
        if args.modo == "listar-empresas":
            _load_companies().validate(report, after)
            if result["exit_code"] != 0:
                raise ValueError("resultado inválido")
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        verifier = _load_verifier()
        if _validate_report(report, verifier) != result["exit_code"]:
            raise ValueError("resultado inválido")
        print(json.dumps(report, ensure_ascii=True, sort_keys=True))
        return result["exit_code"]
    except ConcurrentExecutionError:
        print("INCONCLUSIVO: execucao_concorrente.")
        return 2
    except (Exception, KeyboardInterrupt):
        print("INCONCLUSIVO: supervisão não concluída.")
        return 2
    finally:
        if execution_lock is not None:
            try:
                execution_lock.release()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(_worker() if sys.argv[1:] == ["--worker"] else main())
