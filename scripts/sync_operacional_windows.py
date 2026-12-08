"""Rotina operacional única de extração, validação e envio HTTPS para Agendador de Tarefas do Windows.

Reutiliza integralmente o supervisor (`supervise_sqlanywhere17_metadata.py`),
o extrator isolado (`extract_sqlanywhere17_isolated.py`), a custódia privada
(`ntfs_private_sqlite.py`) e o sender HTTPS (`send_private_https.py`).
Credenciais e chave HMAC são protegidas por Windows DPAPI vinculado à identidade
do usuário de execução, sem armazenamento em texto claro.
"""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from datetime import UTC, date, datetime
import getpass
import importlib.util
import json
import os
from pathlib import Path
import sys
from uuid import UUID
import warnings

SCRIPTS_DIR = Path(__file__).resolve().parent
SRC_DIR = SCRIPTS_DIR.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

DEFAULT_LOCK_NAME = r"Local\IBD-Sync-Operacional-v3"
DEFAULT_TIMEOUT_SECONDS = 30
DEFAULT_MEMORY_LIMIT_BYTES = 256 * 1024 * 1024
DEFAULT_COMPANY = 6
DEFAULT_FONTE_ASO = "monitoramento_saude"
DPAPI_ENTROPY = b"ibd-sync-operacional-v1"
CRYPTPROTECT_UI_FORBIDDEN = 0x04

CREDENTIAL_FIELDS = (
    "server",
    "database",
    "file_identity",
    "uid",
    "pwd",
    "destino",
    "https_url",
    "https_sender_id",
    "https_key_id",
    "https_ca_file",
    "hmac_secret",
)


def _load_script(name: str):
    path = SCRIPTS_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Módulo operacional indisponível: {name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _dpapi_protect(plaintext: bytes) -> bytes:
    """Protege bytes via DPAPI vinculado ao usuário Windows corrente (CurrentUser)."""
    if os.name != "nt":
        raise RuntimeError("DPAPI exige ambiente Windows.")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    in_buf = ctypes.create_string_buffer(plaintext)
    ent_buf = ctypes.create_string_buffer(DPAPI_ENTROPY)
    in_blob = _DATA_BLOB(len(plaintext), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_ubyte)))
    ent_blob = _DATA_BLOB(len(DPAPI_ENTROPY), ctypes.cast(ent_buf, ctypes.POINTER(ctypes.c_ubyte)))
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "IBD Operacional",
        ctypes.byref(ent_blob),
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise RuntimeError("Falha ao proteger credenciais com DPAPI.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(ciphertext: bytes) -> bytes:
    """Desprotege bytes via DPAPI; falha se outra identidade Windows tentar decifrar."""
    if os.name != "nt":
        raise RuntimeError("DPAPI exige ambiente Windows.")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    in_buf = ctypes.create_string_buffer(ciphertext)
    ent_buf = ctypes.create_string_buffer(DPAPI_ENTROPY)
    in_blob = _DATA_BLOB(len(ciphertext), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_ubyte)))
    ent_blob = _DATA_BLOB(len(DPAPI_ENTROPY), ctypes.cast(ent_buf, ctypes.POINTER(ctypes.c_ubyte)))
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise RuntimeError("Falha ao decifrar credenciais DPAPI para a identidade atual.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def default_credentials_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return base / "IBD-Operacional" / "ibd-sync-credentials.dpapi"


def _reject_unsafe_path(path: Path) -> None:
    if path.exists():
        info = path.lstat()
        if path.is_symlink() or (getattr(info, "st_file_attributes", 0) & 0x400):
            raise ValueError("Caminho de credenciais inválido (link/reparse point).")


def _validate_bundle(bundle: dict) -> dict[str, str]:
    if type(bundle) is not dict or set(bundle) != set(CREDENTIAL_FIELDS):
        raise ValueError("Estrutura do pacote de credenciais inválida.")
    cleaned: dict[str, str] = {}
    for key in CREDENTIAL_FIELDS:
        val = bundle[key]
        if type(val) is not str or not val.strip():
            raise ValueError(f"Campo obrigatório ausente: {key}")
        cleaned[key] = val.strip() if key != "pwd" else val
    if cleaned["uid"] != "EXTERNO":
        raise ValueError("UID operacional deve ser EXTERNO.")
    raw_secret = bytes.fromhex(cleaned["hmac_secret"])
    if len(raw_secret) < 32:
        raise ValueError("Chave HMAC deve ter ao menos 32 bytes.")
    return cleaned


def save_dpapi_credentials(path: Path, bundle: dict[str, str], *, protect_fn=_dpapi_protect) -> Path:
    validated = _validate_bundle(bundle)
    resolved = path.expanduser().resolve()
    _reject_unsafe_path(resolved)
    resolved.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _reject_unsafe_path(resolved.parent)
    encoded = json.dumps(validated, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    protected = protect_fn(encoded)
    tmp = resolved.with_name(f".{resolved.name}.{os.getpid()}.tmp")
    try:
        fd = os.open(
            tmp,
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0),
            0o600,
        )
        try:
            os.write(fd, protected)
        finally:
            os.close(fd)
        os.replace(tmp, resolved)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    return resolved


def load_dpapi_credentials(path: Path, *, unprotect_fn=_dpapi_unprotect) -> dict[str, str]:
    resolved = path.expanduser().resolve()
    _reject_unsafe_path(resolved)
    if not resolved.is_file():
        raise FileNotFoundError("Arquivo de credenciais DPAPI não encontrado.")
    raw = resolved.read_bytes()
    if raw.lstrip().startswith(b"{"):
        raise ValueError("Arquivo de credenciais em texto claro recusado; utilize DPAPI.")
    decrypted = unprotect_fn(raw)
    bundle = json.loads(decrypted.decode("utf-8"))
    return _validate_bundle(bundle)


def _write_sanitized_log(log_path: Path | None, line: str) -> None:
    if log_path is None:
        return
    resolved = log_path.expanduser().resolve()
    _reject_unsafe_path(resolved)
    resolved.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    with resolved.open("a", encoding="utf-8") as stream:
        stream.write(f"{stamp} {line}\n")


class _CrossSessionFileLock:
    """Trava exclusiva por arquivo (msvcrt) para proteger sessões Windows distintas (ex.: Session 0 vs RDP)."""

    def __init__(self, lock_file: Path):
        self.lock_file = lock_file
        self._fd: int | None = None

    def acquire(self) -> _CrossSessionFileLock:
        resolved = self.lock_file.expanduser().resolve()
        _reject_unsafe_path(resolved)
        resolved.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _reject_unsafe_path(resolved.parent)
        fd = os.open(resolved, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise RuntimeError("execucao_concorrente_entre_sessoes") from None
        self._fd = fd
        return self

    def close(self) -> None:
        if self._fd is not None:
            fd = self._fd
            self._fd = None
            try:
                if os.name == "nt":
                    import msvcrt

                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            finally:
                os.close(fd)


    def __enter__(self) -> _CrossSessionFileLock:
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.close()
        return False


def run_sync(
    *,
    credentials_path: Path,
    company: int = DEFAULT_COMPANY,
    fonte_aso: str = DEFAULT_FONTE_ASO,
    reference_date: date | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    memory_limit_bytes: int = DEFAULT_MEMORY_LIMIT_BYTES,
    log_path: Path | None = None,
    unprotect_fn=_dpapi_unprotect,
    supervisor_mod=None,
    sender_mod=None,
    private_mod=None,
) -> int:
    """Executa uma rodada única não interativa: mutex -> worker isolado -> envio HTTPS único."""
    if company != DEFAULT_COMPANY:
        raise ValueError("Escopo inicial restrito exclusivamente à empresa 6.")
    if fonte_aso != DEFAULT_FONTE_ASO:
        raise ValueError("Fonte inicial de ASOs restrita exclusivamente a monitoramento_saude.")
    effective_date = reference_date if reference_date is not None else date.today()
    if type(effective_date) is not date:
        raise ValueError("Data-base inválida.")

    sup = supervisor_mod or _load_script("supervise_sqlanywhere17_metadata")
    snd = sender_mod or _load_script("send_private_https")
    prv = private_mod or _load_script("ntfs_private_snapshot")

    with sup.SingleExecutionLock(DEFAULT_LOCK_NAME):
        with _CrossSessionFileLock(
            credentials_path.expanduser().resolve().parent / ".ibd-sync-operacional.lock"
        ):
            try:
                creds = load_dpapi_credentials(credentials_path, unprotect_fn=unprotect_fn)
            except Exception as exc:  # noqa: BLE001 - não expor detalhes de arquivo/DPAPI
                msg = f"INCONCLUSIVO: credenciais_indisponiveis ({type(exc).__name__})"
                print(msg)
                _write_sanitized_log(log_path, msg)
                return 2

            worker_payload_dict = {
                "mode": "extracao-isolada",
                "server": creds["server"],
                "database": creds["database"],
                "file_identity": creds["file_identity"],
                "uid": creds["uid"],
                "pwd": creds["pwd"],
                "destino": creds["destino"],
                "empresas": json.dumps([company]),
                "contrato": "json-v3",
                "snapshot_version": "3",
                "fonte_aso": fonte_aso,
                "data_base": effective_date.isoformat(),
                "retorno_identificador": "yes",
            }
            payload = json.dumps(worker_payload_dict, ensure_ascii=True).encode("ascii")
            worker_script = str((SCRIPTS_DIR / "supervise_sqlanywhere17_metadata.py").resolve())

            result = sup.supervise(
                [sys.executable, "-I", "-B", worker_script, "--worker"],
                payload,
                timeout,
                memory_limit_bytes=memory_limit_bytes,
            )
            if result.get("motivo") != "concluido":
                reason = result.get("motivo", "falha_supervisao")
                if reason not in sup.SUPERVISOR_FAILURES:
                    reason = "falha_supervisao"
                msg = f"INCONCLUSIVO: {reason}"
                print(msg)
                _write_sanitized_log(log_path, msg)
                return 2

            if result.get("exit_code") not in (0, 1, 2) or not result.get("output"):
                msg = "INCONCLUSIVO: resultado_indisponivel"
                print(msg)
                _write_sanitized_log(log_path, msg)
                return 2

            report = json.loads(result["output"])
            if result["exit_code"] != 0:
                motivo = report.get("motivo", "falha_worker") if isinstance(report, dict) else "falha_worker"
                if motivo not in sup.ISOLATED_FAILURES:
                    motivo = "resultado_isolado_invalido"
                msg = f"INCONCLUSIVO: {motivo}"
                print(msg)
                _write_sanitized_log(log_path, msg)
                return 2

            if (
                type(report) is not dict
                or set(report) != {"status", "codigo", "snapshot_id"}
                or report["status"] != "CONCLUIDO"
                or report["codigo"] != "snapshot_v3_gravado"
                or type(report["snapshot_id"]) is not str
                or str(UUID(report["snapshot_id"])) != report["snapshot_id"]
            ):
                msg = "INCONCLUSIVO: resultado_isolado_invalido"
                print(msg)
                _write_sanitized_log(log_path, msg)
                return 2

            snapshot_id = report["snapshot_id"]
            operator_sid = prv._current_sid(*prv._api())
            secret = bytes.fromhex(creds["hmac_secret"])
            try:
                snd.send_private(
                    creds["destino"],
                    snapshot_id,
                    operational_dirs=sup._operational_directories(),
                    operator_sid=operator_sid,
                    url=creds["https_url"],
                    sender_id=creds["https_sender_id"],
                    key_id=creds["https_key_id"],
                    secret=secret,
                    companies=[company],
                    snapshot_version=3,
                    fonte_aso=fonte_aso,
                    cafile=creds["https_ca_file"],
                )
            except Exception as exc:  # noqa: BLE001 - erro HTTPS sanitizado
                code = getattr(exc, "code", None)
                if not (isinstance(code, str) and snd.is_allowed_diagnostic_code(code)):
                    code = "envio_https_falhou"
                msg = f"INCONCLUSIVO: {code}"
                print(msg)
                _write_sanitized_log(log_path, msg)
                return 2
            finally:
                secret = b""

            msg = f"CONCLUIDO: sincronizacao_enviada snapshot_id={snapshot_id} data_base={effective_date.isoformat()}"
            print(msg)
            _write_sanitized_log(log_path, msg)
            return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Sincronização operacional Windows (DPAPI + supervisor + extração isolada + HTTPS)",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--configurar-credenciais", action="store_true")
    mode.add_argument("--executar", action="store_true")
    parser.add_argument("--credenciais", type=Path, default=default_credentials_path())
    parser.add_argument("--empresa", type=int, default=DEFAULT_COMPANY)
    parser.add_argument("--fonte-aso", default=DEFAULT_FONTE_ASO)
    parser.add_argument("--data-base", help="Data-base opcional YYYY-MM-DD (padrão: data corrente)")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--log", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.configurar_credenciais:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            bundle = {
                field: getpass.getpass(f"Informe {field} (entrada oculta): ")
                for field in CREDENTIAL_FIELDS
            }
        saved = save_dpapi_credentials(args.credenciais, bundle)
        print(f"CONCLUIDO: credenciais DPAPI gravadas em {saved}")
        return 0

    ref_date = date.fromisoformat(args.data_base) if args.data_base else None
    return run_sync(
        credentials_path=args.credenciais,
        company=args.empresa,
        fonte_aso=args.fonte_aso,
        reference_date=ref_date,
        timeout=args.timeout,
        log_path=args.log,
    )


if __name__ == "__main__":
    raise SystemExit(main())
