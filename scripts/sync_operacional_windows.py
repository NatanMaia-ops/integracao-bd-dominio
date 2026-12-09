"""Rotina operacional única de extração, validação e envio HTTPS para Agendador de Tarefas do Windows.

Reutiliza integralmente o supervisor (`supervise_sqlanywhere17_metadata.py`),
o extrator isolado (`extract_sqlanywhere17_isolated.py`), a custódia privada
(`ntfs_private_sqlite.py`) e o sender HTTPS (`send_private_https.py`).
Segredos (`pwd` e `hmac_secret`) são protegidos exclusivamente por Windows DPAPI
vinculado à identidade do usuário de execução; parâmetros não sensíveis ficam em
configuração persistente protegida por ACLs NTFS.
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
import subprocess
import sys
from uuid import UUID
import warnings

SCRIPTS_DIR = Path(__file__).resolve().parent
SRC_DIR = SCRIPTS_DIR.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from integracao_bd_dominio.config import parse_extraction_companies  # noqa: E402

DEFAULT_LOCK_NAME = r"Local\IBD-Sync-Operacional-v3"
DEFAULT_TIMEOUT_SECONDS = 30
DEFAULT_MEMORY_LIMIT_BYTES = 256 * 1024 * 1024
DEFAULT_COMPANY = 6
DEFAULT_FONTE_ASO = "monitoramento_saude"
DPAPI_ENTROPY = b"ibd-sync-operacional-v1"
CRYPTPROTECT_UI_FORBIDDEN = 0x04

NON_SENSITIVE_FIELDS = (
    "server",
    "database",
    "file_identity",
    "uid",
    "destino",
    "https_url",
    "https_sender_id",
    "https_key_id",
    "https_ca_file",
)
SECRET_FIELDS = ("pwd", "hmac_secret")
CREDENTIAL_FIELDS = NON_SENSITIVE_FIELDS + SECRET_FIELDS

HOMOLOGATED_DEFAULTS = {
    "uid": "EXTERNO",
}

REQUIRED_OPERATIONAL_SCRIPTS = (
    "supervise_sqlanywhere17_metadata.py",
    "verify_sqlanywhere17_metadata.py",
    "extract_sqlanywhere17_isolated.py",
    "ntfs_private_snapshot.py",
    "ntfs_no_replace.py",
    "ntfs_private_sqlite.py",
    "isolated_sqlite_transactions.py",
    "send_private_https.py",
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
        raise RuntimeError("Falha ao proteger segredos com DPAPI.")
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
        raise RuntimeError("Falha ao decifrar segredos DPAPI para a identidade atual.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def default_credentials_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return base / "IBD-Operacional" / "ibd-sync-credentials.dpapi"


def config_path_for(credentials_path: Path) -> Path:
    return credentials_path.expanduser().resolve().with_name("ibd-sync-config.json")


def _reject_unsafe_path(path: Path) -> None:
    if path.exists():
        info = path.lstat()
        if path.is_symlink() or (getattr(info, "st_file_attributes", 0) & 0x400):
            raise ValueError("Caminho inválido (link/reparse point).")


def _harden_private_acl(target: Path, *, private_mod=None) -> None:
    """Restringe ACL NTFS ao SID da identidade corrente quando em Windows."""
    if os.name != "nt":
        return
    prv = private_mod or _load_script("ntfs_private_snapshot")
    sid = prv._current_sid(*prv._api())
    subprocess.run(
        ["icacls", str(target), "/inheritance:r", "/grant:r", f"*{sid}:F"],
        shell=False,
        check=True,
        capture_output=True,
    )


def _atomic_write_bytes(path: Path, data: bytes, *, private_mod=None) -> Path:
    resolved = path.expanduser().resolve()
    _reject_unsafe_path(resolved)
    resolved.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _reject_unsafe_path(resolved.parent)
    tmp = resolved.with_name(f".{resolved.name}.{os.getpid()}.tmp")
    try:
        fd = os.open(
            tmp,
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0),
            0o600,
        )
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        _harden_private_acl(tmp, private_mod=private_mod)
        os.replace(tmp, resolved)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    return resolved


def _validate_non_sensitive(config: dict) -> dict[str, str]:
    if type(config) is not dict or set(config) != set(NON_SENSITIVE_FIELDS):
        raise ValueError("configuracao_estrutura_invalida")
    cleaned: dict[str, str] = {}
    for key in NON_SENSITIVE_FIELDS:
        val = config[key]
        if type(val) is not str or not val.strip():
            raise ValueError(f"campo_obrigatorio_ausente:{key}")
        cleaned[key] = val.strip()
    if cleaned["uid"] != "EXTERNO":
        raise ValueError("uid_invalido")
    if not cleaned["https_url"].startswith("https://"):
        raise ValueError("url_https_invalida")
    return cleaned


def _validate_secrets(secrets_dict: dict) -> dict[str, str]:
    if type(secrets_dict) is not dict or set(secrets_dict) != set(SECRET_FIELDS):
        raise ValueError("segredos_estrutura_invalida")
    pwd = secrets_dict["pwd"]
    hmac_secret = secrets_dict["hmac_secret"]
    if type(pwd) is not str or not pwd:
        raise ValueError("senha_odbc_ausente")
    if type(hmac_secret) is not str or not hmac_secret.strip():
        raise ValueError("chave_hmac_ausente")
    cleaned_hmac = hmac_secret.strip()
    try:
        raw_secret = bytes.fromhex(cleaned_hmac)
    except ValueError:
        raise ValueError("chave_hmac_invalida") from None
    if len(raw_secret) < 32:
        raise ValueError("chave_hmac_curta")
    return {"pwd": pwd, "hmac_secret": cleaned_hmac}


def _validate_bundle(bundle: dict) -> dict[str, str]:
    if type(bundle) is not dict or set(bundle) != set(CREDENTIAL_FIELDS):
        raise ValueError("credenciais_estrutura_invalida")
    non_sens = _validate_non_sensitive({k: bundle[k] for k in NON_SENSITIVE_FIELDS})
    secs = _validate_secrets({k: bundle[k] for k in SECRET_FIELDS})
    return {**non_sens, **secs}


def save_split_configuration(
    credentials_path: Path,
    bundle: dict[str, str],
    *,
    protect_fn=_dpapi_protect,
    private_mod=None,
) -> tuple[Path, Path]:
    """Grava parâmetros não sensíveis em JSON (ACL privada) e segredos exclusivamente via DPAPI."""
    validated = _validate_bundle(bundle)
    non_sens = {k: validated[k] for k in NON_SENSITIVE_FIELDS}
    secs = {k: validated[k] for k in SECRET_FIELDS}

    cfg_file = config_path_for(credentials_path)
    cfg_bytes = json.dumps(non_sens, indent=2, ensure_ascii=False).encode("utf-8")
    sec_bytes = json.dumps(secs, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    protected_secs = protect_fn(sec_bytes)

    _atomic_write_bytes(cfg_file, cfg_bytes, private_mod=private_mod)
    cred_file = _atomic_write_bytes(credentials_path, protected_secs, private_mod=private_mod)
    return cfg_file, cred_file


def save_dpapi_credentials(path: Path, bundle: dict[str, str], *, protect_fn=_dpapi_protect) -> Path:
    """Mantido para compatibilidade; grava configuração dividida (JSON ACL + segredos DPAPI)."""
    _, cred_file = save_split_configuration(path, bundle, protect_fn=protect_fn)
    return cred_file


def load_dpapi_credentials(
    path: Path,
    *,
    unprotect_fn=_dpapi_unprotect,
    protect_fn=_dpapi_protect,
    private_mod=None,
) -> dict[str, str]:
    """Carrega configuração; se encontrar DPAPI legado (11 campos), migra atomicamente."""
    resolved = path.expanduser().resolve()
    _reject_unsafe_path(resolved)
    if not resolved.is_file():
        raise FileNotFoundError("Arquivo de credenciais DPAPI não encontrado.")
    raw = resolved.read_bytes()
    if raw.lstrip().startswith(b"{"):
        raise ValueError("Arquivo de credenciais em texto claro recusado; utilize DPAPI.")
    decrypted = json.loads(unprotect_fn(raw).decode("utf-8"))

    cfg_file = config_path_for(resolved)
    if set(decrypted) == set(CREDENTIAL_FIELDS):
        bundle = _validate_bundle(decrypted)
        if not cfg_file.exists():
            # Migração automática e atômica: preserva .dpapi original se a gravação falhar.
            save_split_configuration(
                resolved,
                bundle,
                protect_fn=protect_fn,
                private_mod=private_mod,
            )
        return bundle

    if not cfg_file.is_file():
        raise FileNotFoundError("Arquivo de configuração não encontrado.")
    _reject_unsafe_path(cfg_file)
    raw_cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
    if any(secret_key in raw_cfg for secret_key in SECRET_FIELDS):
        raise ValueError("Segredo encontrado em texto claro na configuração; recusado.")
    non_sens = _validate_non_sensitive(raw_cfg)
    secs = _validate_secrets(decrypted)
    return {**non_sens, **secs}


def validate_operational_configuration(
    creds: dict[str, str],
    *,
    supervisor_mod=None,
    private_mod=None,
) -> tuple[bool, str]:
    """Valida configuração sem executar consultas ODBC nem transmissões HTTPS."""
    try:
        _validate_bundle(creds)
    except ValueError as err:
        return False, str(err)

    sup = supervisor_mod or _load_script("supervise_sqlanywhere17_metadata")
    prv = private_mod or _load_script("ntfs_private_snapshot")

    scripts_root = Path(getattr(sup, "__file__", SCRIPTS_DIR / "supervise_sqlanywhere17_metadata.py")).resolve().parent
    for script_name in REQUIRED_OPERATIONAL_SCRIPTS:
        if not (scripts_root / script_name).is_file():
            return False, f"modulo_operacional_ausente:{script_name}"

    ca_path = Path(creds["https_ca_file"])
    if not ca_path.is_file():
        return False, "ca_file_ausente"

    try:
        operator_sid = prv._current_sid(*prv._api())
        prv.validate_private_directory(
            creds["destino"],
            operator_sid=operator_sid,
            operational_dirs=sup._operational_directories(),
        )
    except Exception:  # noqa: BLE001 - não expor caminho interno
        return False, "destino_ntfs_invalido"

    return True, "configuracao_valida"


def format_public_configuration(creds: dict[str, str]) -> str:
    """Formata apenas parâmetros não sensíveis e presença dos segredos."""
    lines = ["Configuração operacional atual (sem segredos):"]
    for key in NON_SENSITIVE_FIELDS:
        lines.append(f"  {key}: {creds[key]}")
    lines.append(f"  empresa: {DEFAULT_COMPANY}")
    lines.append(f"  fonte_aso: {DEFAULT_FONTE_ASO}")
    lines.append("  snapshot_version: 3")
    lines.append(f"  pwd: {'configurada' if creds.get('pwd') else 'ausente'}")
    hmac_len = len(bytes.fromhex(creds["hmac_secret"])) if creds.get("hmac_secret") else 0
    lines.append(f"  hmac_secret: configurada ({hmac_len} bytes)" if hmac_len else "  hmac_secret: ausente")
    return "\n".join(lines)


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


def _write_sanitized_log(log_path: Path | None, line: str) -> None:
    if log_path is None:
        return
    resolved = log_path.expanduser().resolve()
    _reject_unsafe_path(resolved)
    resolved.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    with resolved.open("a", encoding="utf-8") as stream:
        stream.write(f"{stamp} {line}\n")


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
    protect_fn=_dpapi_protect,
    supervisor_mod=None,
    sender_mod=None,
    private_mod=None,
    companies=None,
) -> int:
    """Executa uma rodada única não interativa: mutex -> validação -> worker isolado -> envio HTTPS único.

    `companies` (lista explícita e validada) ativa o modo multiempresa: falhas e divergências são
    isoladas por empresa, somente as empresas íntegras são publicadas e o retorno é 3 quando houve
    publicação parcial. Sem `companies`, vale o comportamento legado restrito à empresa 6.
    """
    multi = companies is not None
    if multi:
        scope = parse_extraction_companies(companies)
    else:
        if company != DEFAULT_COMPANY:
            raise ValueError("Escopo inicial restrito exclusivamente à empresa 6.")
        scope = (company,)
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
                creds = load_dpapi_credentials(
                    credentials_path,
                    unprotect_fn=unprotect_fn,
                    protect_fn=protect_fn,
                    private_mod=prv,
                )
            except Exception as exc:  # noqa: BLE001 - não expor detalhes de arquivo/DPAPI
                msg = f"INCONCLUSIVO: credenciais_indisponiveis ({type(exc).__name__})"
                print(msg)
                _write_sanitized_log(log_path, msg)
                return 2

            ok_cfg, reason_cfg = validate_operational_configuration(
                creds, supervisor_mod=sup, private_mod=prv
            )
            if not ok_cfg:
                msg = f"INCONCLUSIVO: {reason_cfg}"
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
                "empresas": json.dumps(list(scope)),
                "contrato": "json-v3",
                "snapshot_version": "3",
                "fonte_aso": fonte_aso,
                "data_base": effective_date.isoformat(),
                "retorno_identificador": "yes",
                **({"isolar_falhas_empresa": "yes"} if multi else {}),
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
                detail = result.get("detalhe")
                suffix = f" ({detail})" if detail in ("excesso_de_saida", "falha_comunicacao", "encerramento_anormal_worker") else ""
                msg = f"INCONCLUSIVO: {reason}{suffix}"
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
                limpeza = report.get("limpeza") if isinstance(report, dict) else None
                limpeza_str = f" limpeza={','.join(limpeza)}" if isinstance(limpeza, list) and limpeza else ""
                msg = f"INCONCLUSIVO: {motivo}{limpeza_str}"
                print(msg)
                _write_sanitized_log(log_path, msg)
                return 2

            expected_keys = {"status", "codigo", "snapshot_id"} | ({"empresas", "omitidas"} if multi else set())
            if (
                type(report) is not dict
                or set(report) != expected_keys
                or report["status"] != "CONCLUIDO"
                or report["codigo"] != "snapshot_v3_gravado"
                or type(report["snapshot_id"]) is not str
                or str(UUID(report["snapshot_id"])) != report["snapshot_id"]
            ):
                msg = "INCONCLUSIVO: resultado_isolado_invalido"
                print(msg)
                _write_sanitized_log(log_path, msg)
                return 2

            published, omitted = list(scope), []
            if multi:
                published, omitted = report["empresas"], report["omitidas"]
                if (
                    type(published) is not list or type(omitted) is not list or not published
                    or any(type(item) is not int for item in published + omitted)
                    or set(published) & set(omitted)
                    or set(published) | set(omitted) != set(scope)
                    or len(set(published)) != len(published) or len(set(omitted)) != len(omitted)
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
                    companies=list(published),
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

            if multi:
                def _join(items):
                    return ",".join(str(item) for item in sorted(items)) or "-"
                status = "CONCLUIDO" if not omitted else "PARCIAL"
                msg = (f"{status}: sincronizacao_enviada snapshot_id={snapshot_id} "
                       f"empresas_publicadas={_join(published)} empresas_omitidas={_join(omitted)} "
                       f"data_base={effective_date.isoformat()}")
                print(msg)
                _write_sanitized_log(log_path, msg)
                return 3 if omitted else 0
            msg = f"CONCLUIDO: sincronizacao_enviada snapshot_id={snapshot_id} data_base={effective_date.isoformat()}"
            print(msg)
            _write_sanitized_log(log_path, msg)
            return 0


def _prompt_non_sensitive(field: str, current: str | None = None) -> str:
    default = current if current is not None else HOMOLOGATED_DEFAULTS.get(field)
    suffix = f" [{default}]" if default else ""
    raw = input(f"Informe {field}{suffix}: ").strip()
    return raw if raw else (default or "")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Sincronização operacional Windows (DPAPI + configuração ACL + supervisor + HTTPS)",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--configurar-credenciais", action="store_true")
    mode.add_argument("--validar-configuracao", action="store_true")
    mode.add_argument("--mostrar-configuracao", action="store_true")
    mode.add_argument("--editar-campo", choices=CREDENTIAL_FIELDS)
    mode.add_argument("--executar", action="store_true")
    parser.add_argument("--valor", help="Novo valor apenas para campos não sensíveis com --editar-campo")
    parser.add_argument("--credenciais", type=Path, default=default_credentials_path())
    parser.add_argument("--empresa", type=int, default=DEFAULT_COMPANY)
    parser.add_argument("--empresas", help="Lista explícita de empresas autorizadas (ex.: 6,7,8); ativa o modo multiempresa")
    parser.add_argument("--fonte-aso", default=DEFAULT_FONTE_ASO)
    parser.add_argument("--data-base", help="Data-base opcional YYYY-MM-DD (padrão: data corrente)")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--log", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.configurar_credenciais:
        existing: dict[str, str] = {}
        if args.credenciais.exists():
            try:
                existing = load_dpapi_credentials(args.credenciais)
            except Exception:  # noqa: BLE001
                existing = {}
        bundle: dict[str, str] = {}
        for field in NON_SENSITIVE_FIELDS:
            bundle[field] = _prompt_non_sensitive(field, existing.get(field))
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            for field in SECRET_FIELDS:
                prompt_text = f"Informe {field} (entrada oculta"
                if existing.get(field):
                    prompt_text += "; Enter mantém atual"
                prompt_text += "): "
                entered = getpass.getpass(prompt_text)
                bundle[field] = entered if entered else existing.get(field, "")
        cfg_file, cred_file = save_split_configuration(args.credenciais, bundle)
        print(f"CONCLUIDO: configuracao gravada em {cfg_file} e segredos DPAPI em {cred_file}")
        return 0

    if args.mostrar_configuracao:
        creds = load_dpapi_credentials(args.credenciais)
        print(format_public_configuration(creds))
        return 0

    if args.validar_configuracao:
        try:
            creds = load_dpapi_credentials(args.credenciais)
        except Exception as exc:  # noqa: BLE001
            print(f"INCONCLUSIVO: credenciais_indisponiveis ({type(exc).__name__})")
            return 2
        ok, reason = validate_operational_configuration(creds)
        if not ok:
            print(f"INCONCLUSIVO: {reason}")
            return 2
        print("CONCLUIDO: configuracao_valida")
        return 0

    if args.editar_campo:
        if args.editar_campo in SECRET_FIELDS and args.valor is not None:
            print("INCONCLUSIVO: segredo_em_linha_de_comando_recusado")
            return 2
        creds = load_dpapi_credentials(args.credenciais)
        if args.editar_campo in SECRET_FIELDS:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                new_val = getpass.getpass(f"Novo valor para {args.editar_campo} (entrada oculta): ")
        else:
            new_val = args.valor if args.valor is not None else _prompt_non_sensitive(args.editar_campo, creds.get(args.editar_campo))
        updated = {**creds, args.editar_campo: new_val}
        save_split_configuration(args.credenciais, updated)
        print(f"CONCLUIDO: campo_atualizado ({args.editar_campo})")
        return 0

    ref_date = date.fromisoformat(args.data_base) if args.data_base else None
    return run_sync(
        credentials_path=args.credenciais,
        company=args.empresa,
        companies=parse_extraction_companies(args.empresas) if args.empresas is not None else None,
        fonte_aso=args.fonte_aso,
        reference_date=ref_date,
        timeout=args.timeout,
        log_path=args.log,
    )


if __name__ == "__main__":
    raise SystemExit(main())
