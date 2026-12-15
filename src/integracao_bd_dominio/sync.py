"""Orquestração local de envio e importação, sem abrir conexões por si só."""

import argparse
import ctypes
import errno
import hashlib
import hmac
import json
import os
import re
import socket
import sqlite3
import stat
import subprocess
import tempfile
from contextlib import contextmanager, nullcontext
from ctypes import wintypes
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol
from uuid import UUID, uuid4

from integracao_bd_dominio import incidents
from integracao_bd_dominio.config import executable_extraction_scope, parse_extraction_companies, snapshot_v3_enabled
from integracao_bd_dominio.extractor import extract_snapshot, write_snapshot
from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio.snapshots import (
    SnapshotRejected,
    _sqlite_read_gid,
    database_path,
    import_company_snapshot,
    import_snapshot,
    load_snapshot,
    read_snapshot_file,
    recorded_sha256,
    timestamp_is_future,
    validate_snapshot,
)


class Transport(Protocol):
    def send(self, local_file: Path, snapshot_id: str) -> None: ...


def _private_directory(value):
    path = database_path(Path(value) / "sentinel").parent
    if not path.is_dir():
        raise ValueError("Diretório privado inexistente")
    return path


def _expected_inbox_uid():
    configured = os.environ.get("IBD_INBOX_OWNER_UID")
    if configured is None:
        return os.getuid()
    try:
        uid = int(configured)
    except ValueError as error:
        raise ValueError("IBD_INBOX_OWNER_UID inválido") from error
    if uid < 0:
        raise ValueError("IBD_INBOX_OWNER_UID inválido")
    return uid


def _configured_id(name):
    """Lê UID/GID decimal positivo; ausência significa configuração desativada."""
    value = os.environ.get(name)
    if value is None:
        return None
    if len(value) > 10 or not value.isascii() or not value.isdecimal():
        raise ValueError(f"{name} deve ser um identificador decimal positivo")
    number = int(value)
    if not 0 < number < 2**32 - 1:
        raise ValueError(f"{name} fora do intervalo permitido")
    return number


# Inbox compartilhado: dono importador, grupo da conta SFTP, setgid + sticky,
# grupo com escrita/travessia (leitura opcional) e nenhum acesso para outros.
_SHARED_INBOX_MODES = frozenset({0o3770, 0o3730})
# Arquivo recebido: sem execução, setuid/setgid/sticky, escrita de grupo ou outros.
_SHARED_FILE_FORBIDDEN = 0o7137


class NonRegularEntry(ValueError):
    """Entrada que não pode ser movida com segurança e exige inspeção manual."""


@dataclass(frozen=True)
class ReceiverLayout:
    """Locais e identidades validados para uma execução do receptor."""

    inbox: Path
    control: Path
    file_uid: int | None
    shared_gid: int | None = None
    custody_directory: Path | None = None

    @property
    def shared(self):
        return self.shared_gid is not None

    def check_file(self, info):
        """Valida metadados do arquivo efetivamente aberto (ou do lstat prévio)."""
        if stat.S_ISLNK(info.st_mode):
            raise ValueError("Link simbólico no diretório de entrada")
        if not stat.S_ISREG(info.st_mode):
            raise NonRegularEntry("Arquivo de entrada não é regular")
        if os.name == "nt":
            return
        if info.st_uid != self.file_uid or info.st_nlink != 1:
            raise ValueError("Proprietário ou permissões do snapshot inválidos")
        if self.shared:
            if (
                info.st_gid != self.shared_gid
                or info.st_mode & _SHARED_FILE_FORBIDDEN
                or not info.st_mode & stat.S_IRGRP
            ):
                raise ValueError("Proprietário ou permissões do snapshot inválidos")
        elif info.st_mode & 0o027:
            raise ValueError("Proprietário ou permissões do snapshot inválidos")


def _state_directory(value, inbox):
    raw = Path(value).expanduser()
    if raw.is_symlink():
        raise ValueError("Diretório de controle não pode ser link simbólico")
    control = _private_directory(raw)
    if control == inbox or inbox in control.parents or control in inbox.parents:
        raise ValueError("Diretório de controle deve ser separado do inbox")
    if os.name != "nt":
        info = control.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Proprietário ou permissões do diretório de controle")
        if info.st_dev != inbox.stat().st_dev:
            # A quarentena usa rename atômico; cópia de conteúdo não confiável
            # entre sistemas de arquivos não é feita.
            raise ValueError(
                "Controle e inbox devem estar no mesmo sistema de arquivos"
            )
    return control


def _check_shared_identities(sender_uid, shared_gid):
    import grp
    import pwd

    importer = os.getuid()
    if os.environ.get("IBD_INBOX_OWNER_UID") is not None and (
        _expected_inbox_uid() != importer
    ):
        raise ValueError("No inbox compartilhado, o diretório pertence ao importador")
    if sender_uid == importer:
        raise ValueError("IBD_INBOX_SENDER_UID deve diferir do importador")
    try:
        pwd.getpwuid(sender_uid)
    except KeyError as error:
        raise ValueError("IBD_INBOX_SENDER_UID não identifica um usuário") from error
    try:
        grp.getgrgid(shared_gid)
    except KeyError as error:
        raise ValueError("IBD_INBOX_SHARED_GID não identifica um grupo") from error
    if shared_gid == os.getegid():
        raise ValueError("IBD_INBOX_SHARED_GID deve ser um grupo dedicado")
    if shared_gid not in os.getgroups():
        raise ValueError("Importador não pertence ao grupo compartilhado")
    if shared_gid == _sqlite_read_gid():
        raise ValueError("Grupo do inbox não pode ser o grupo de leitura do SQLite")


def receiver_layout(directory):
    """Valida inbox, identidades e local dos controles antes de qualquer escrita."""
    sender_uid = _configured_id("IBD_INBOX_SENDER_UID")
    shared_gid = _configured_id("IBD_INBOX_SHARED_GID")
    state_value = os.environ.get("IBD_RECEIVER_STATE_DIR")
    if (sender_uid is None) != (shared_gid is None):
        raise ValueError(
            "IBD_INBOX_SENDER_UID e IBD_INBOX_SHARED_GID devem ser configurados juntos"
        )
    raw = Path(directory).expanduser()
    if raw.is_symlink():
        raise ValueError("Diretório de entrada não pode ser link simbólico")
    inbox = _private_directory(raw)
    if shared_gid is None:
        file_uid = None
        if os.name != "nt":
            file_uid = _expected_inbox_uid()
            info = inbox.stat()
            if info.st_uid != file_uid or info.st_mode & 0o027:
                raise ValueError("Proprietário ou permissões do inbox inválidos")
    else:
        if os.name == "nt":
            raise ValueError("Inbox compartilhado exige permissões POSIX")
        if state_value is None:
            raise ValueError("Inbox compartilhado exige IBD_RECEIVER_STATE_DIR")
        _check_shared_identities(sender_uid, shared_gid)
        info = inbox.stat()
        if (
            info.st_uid != os.getuid()
            or info.st_gid != shared_gid
            or stat.S_IMODE(info.st_mode) not in _SHARED_INBOX_MODES
        ):
            raise ValueError("Proprietário ou permissões do inbox compartilhado")
        file_uid = sender_uid
    if state_value is None:
        control = inbox
    else:
        control = _state_directory(state_value, inbox)
        legacy_lock = inbox / ".receiver.lock"
        try:
            legacy = legacy_lock.lstat()
        except FileNotFoundError:
            legacy = None
        if legacy is not None and (os.name == "nt" or legacy.st_uid == os.getuid()):
            # Uma versão anterior pode estar em execução com o lock no inbox.
            raise RuntimeError("Lock legado do receptor presente no inbox")
    custody_value = os.environ.get('IBD_RECEIVER_CUSTODY_DIR')
    custody = None
    if custody_value:
        raw_custody = Path(custody_value).expanduser()
        if raw_custody.is_symlink():
            raise ValueError('Diretório de custódia inválido')
        custody = _private_directory(raw_custody)
        if any(custody == other or custody in other.parents or other in custody.parents for other in (inbox, control)):
            raise ValueError('Custódia deve ser separada da inbox e dos incidentes')
        if os.name != 'nt':
            info = custody.stat()
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError('Permissões de custódia inválidas')
    return ReceiverLayout(inbox, control, file_uid, shared_gid, custody)


_READ_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)  # FIFO não bloqueia a abertura.
    | getattr(os, "O_NOCTTY", 0)
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_BINARY", 0)
)


def _fingerprint(info):
    identity = (info.st_ino, info.st_size, info.st_mtime_ns)
    if os.name == "nt":
        return identity
    return identity + (
        info.st_dev,
        info.st_mode,
        info.st_uid,
        info.st_gid,
        info.st_nlink,
        info.st_ctime_ns,
    )


def _manifest_path(path):
    return path.with_name(path.name + ".manifest.json")


def _no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Campo duplicado no manifesto")
        result[key] = value
    return result


def _manifest(content, snapshot, filename):
    return {"manifest_version": 1, "snapshot_id": snapshot["snapshot_id"],
            "snapshot_version": snapshot["version"], "filename": filename,
            "sha256": hashlib.sha256(content).hexdigest()}


def _verify_manifest(raw, content, snapshot, filename):
    if len(raw) > 2048:
        raise ValueError("Manifesto excede limite")
    record = json.loads(raw, object_pairs_hook=_no_duplicate_keys)
    expected = _manifest(content, snapshot, filename)
    if (type(record) is not dict or set(record) != set(expected)
            or type(record["manifest_version"]) is not int
            or type(record["snapshot_version"]) is not int
            or any(type(record[key]) is not str for key in ("snapshot_id", "filename", "sha256"))
            or not re.fullmatch(r"[0-9a-f]{64}", record["sha256"])
            or any(record[key] != value for key, value in expected.items() if key != "sha256")
            or not hmac.compare_digest(record["sha256"], expected["sha256"])):
        raise ValueError("Manifesto de integridade inválido")


def _local_pair(path, snapshot_id, *, create=False, allow_v3=False):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Snapshot local inválido")
    if path.stat().st_size > data_limits().snapshot_bytes:
        raise ValueError("Tamanho do snapshot excedido")
    content = path.read_bytes()
    if len(content) > data_limits().snapshot_bytes:
        raise ValueError("Tamanho do snapshot excedido")
    snapshot = validate_snapshot(json.loads(content), allow_v3=allow_v3)
    if snapshot["snapshot_id"] != snapshot_id or path.name != f"{snapshot_id}.snapshot.json":
        raise ValueError("Identidade do snapshot divergente")
    manifest_path = _manifest_path(path)
    if create:
        raw = (json.dumps(_manifest(content, snapshot, path.name), separators=(",", ":"),
                          ensure_ascii=True) + "\n").encode("ascii")
        fd = os.open(manifest_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError("Manifesto local ausente ou inválido")
    if manifest_path.stat().st_size > 2048:
        raise ValueError("Manifesto excede limite")
    _verify_manifest(manifest_path.read_bytes(), content, snapshot, path.name)
    return manifest_path


def _read_received(path, layout, before, *, allow_v3=False):
    """Lê uma única vez pelo descritor validado e devolve os dados validados.

    O remetente pode alterar o próprio arquivo; por isso a validação de esquema
    e a importação usam o mesmo buffer, e mudanças observadas são rejeitadas.
    """
    layout.check_file(before)
    descriptor = os.open(path, _READ_FLAGS)
    try:
        opened = os.fstat(descriptor)
        layout.check_file(opened)
        if _fingerprint(opened) != _fingerprint(before):
            raise ValueError("Snapshot substituído durante a abertura")
        limit = data_limits().snapshot_bytes
        if opened.st_size > limit:
            raise ValueError("Tamanho do snapshot excedido")
        chunks = []
        remaining = limit + 1
        while remaining > 0:
            chunk = os.read(descriptor, min(remaining, 1024 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        after = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    content = b"".join(chunks)
    if len(content) > limit:
        raise ValueError("Tamanho do snapshot excedido")
    if len(content) != opened.st_size or _fingerprint(after) != _fingerprint(opened):
        raise ValueError("Snapshot alterado durante a leitura")
    data = validate_snapshot(json.loads(content), allow_v3=allow_v3)
    if path.name != f"{data['snapshot_id']}.snapshot.json":
        raise ValueError("Nome do snapshot inconsistente")
    manifest_path = _manifest_path(path)
    manifest_before = manifest_path.lstat()
    layout.check_file(manifest_before)
    manifest_fd = os.open(manifest_path, _READ_FLAGS)
    try:
        manifest_opened = os.fstat(manifest_fd)
        layout.check_file(manifest_opened)
        if _fingerprint(manifest_opened) != _fingerprint(manifest_before) or manifest_opened.st_size > 2048:
            raise ValueError("Manifesto alterado ou excede limite")
        raw = os.read(manifest_fd, 2049)
        manifest_after = os.fstat(manifest_fd)
    finally:
        os.close(manifest_fd)
    if len(raw) != manifest_opened.st_size or _fingerprint(manifest_after) != _fingerprint(manifest_opened):
        raise ValueError("Manifesto alterado durante leitura")
    _verify_manifest(raw, content, data, path.name)
    return data, hashlib.sha256(content).hexdigest()


_ATTEMPT_NAME = re.compile(r"attempt-[0-9a-f]{32}")
# Estados registrados por tentativa na custódia; os terminais nunca são reprocessados.
_TERMINAL_STATES = ("imported", "duplicate", "superseded", "rejected")


def _write_private(path, contents):
    """Cria um arquivo privado novo; nunca sobrescreve uma entrada existente."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(contents)
        stream.flush()
        os.fsync(stream.fileno())


def _custody_root(layout):
    """Área privada do importador com os bytes recebidos e a decisão de cada tentativa."""
    # A separação de identidades e o controle privado são obrigatórios em POSIX.
    if layout.control == layout.inbox or (os.name != "nt" and not layout.shared):
        raise ValueError("Custódia privada com identidade separada não configurada")
    folder = layout.custody_directory or (layout.control / "custody")
    folder.mkdir(mode=0o700, exist_ok=True)
    info = folder.lstat()
    if incidents._is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise ValueError("Custódia inválida")
    if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("Permissões da custódia inválidas")
    return folder


def _custody_state(target):
    """None (sem custódia), 'copied', 'validated' ou um estado terminal."""
    info = incidents._entry(target)
    if info is None:
        return None
    if incidents._is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise ValueError("Entrada de custódia inválida")
    names = set(os.listdir(target))
    for state in _TERMINAL_STATES:
        if f"{state}.json" in names:
            return state
    return "validated" if "validated.json" in names else "copied"


def _custody_record(target, state, **fields):
    # Somente identificadores, hash e códigos de motivo: nenhum dado de funcionário.
    payload = {"state": state, "at": datetime.now(UTC).isoformat(), **fields}
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=True) + "\n"
    _write_private(target / f"{state}.json", raw.encode("ascii"))


def _reject_attempt(custody, name, reason):
    """Registra a rejeição sem copiar conteúdo; a tentativa original fica intacta."""
    target = custody / name
    try:
        target.mkdir(mode=0o700)
    except FileExistsError:
        return  # Outro processamento já registrou esta tentativa.
    _custody_record(target, "rejected", reason=reason)
    _flush_rename(custody)


def _take_custody(layout, custody, attempt):
    """Copia uma tentativa concluída para a custódia, de forma atômica.

    Devolve None (pendente ou já registrada por outro processamento), 'rejected'
    ou 'inspection'. A cópia é publicada por rename de um diretório temporário
    privado e nunca substitui uma entrada de custódia existente.
    """
    try:
        entries = _read_attempt_entries(layout, attempt)
    except FileNotFoundError:
        return None  # Removida pelo remetente entre a listagem e a leitura.
    except NonRegularEntry:
        _reject_attempt(custody, attempt.name, "unsafe_entry")
        return "inspection"
    except _REJECTABLE:
        _reject_attempt(custody, attempt.name, "invalid_attempt")
        return "rejected"
    if entries is None:
        return None
    name, content, manifest = entries
    temporary = Path(tempfile.mkdtemp(prefix=".incoming-", dir=custody))
    try:
        if os.name != "nt":
            temporary.chmod(0o700)
        _write_private(temporary / name, content)
        _write_private(temporary / (name + ".manifest.json"), manifest)
        _flush_rename(temporary)
        try:
            os.rename(temporary, custody / attempt.name)
        except OSError:
            if incidents._entry(custody / attempt.name) is None:
                raise
            return None  # Já custodiada por outro processamento; não substituir.
        _flush_rename(custody)
        return "copied"
    finally:
        # Remove somente a cópia temporária deste processo, quando não publicada.
        if incidents._entry(temporary) is not None:
            for child in os.listdir(temporary):
                (temporary / child).unlink()
            temporary.rmdir()


def _read_custody(target, *, allow_v3=False):
    """Valida e devolve os bytes custodiados; nunca relê a entrada SFTP."""
    names = [name for name in os.listdir(target) if incidents.is_snapshot_name(name)]
    if len(names) != 1:
        raise ValueError("Custódia sem snapshot único")
    path = target / names[0]
    private = ReceiverLayout(target, target, os.getuid() if os.name != "nt" else None)
    return _read_received(path, private, path.lstat(), allow_v3=allow_v3)


def _read_attempt_entries(layout, attempt):
    """Lê snapshot, manifesto e marcador de uma tentativa concluída.

    Devolve None enquanto o marcador não existir. O marcador indica apenas que
    o remetente terminou de publicar; não comprova integridade nem autenticidade.
    """
    if not _ATTEMPT_NAME.fullmatch(attempt.name):
        raise ValueError("Nome de tentativa inválido")
    info = attempt.lstat()
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise NonRegularEntry("Tentativa não é diretório seguro")
    if os.name != "nt" and (info.st_uid != layout.file_uid or info.st_mode & 0o022):
        raise ValueError("Proprietário ou permissões da tentativa inválidos")
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    directory_fd = os.open(attempt, flags) if os.name != "nt" else None
    try:
        if directory_fd is not None:
            if not os.path.samestat(info, os.fstat(directory_fd)):
                raise ValueError("Tentativa substituída")
            names = os.listdir(directory_fd)
        else:
            names = os.listdir(attempt)
        if "ready" not in names:
            return None
        snapshots = [name for name in names if incidents.is_snapshot_name(name)]
        if len(snapshots) != 1:
            raise ValueError("Estrutura de tentativa inválida")
        name = snapshots[0]
        manifest_name = name + ".manifest.json"
        if set(names) != {name, manifest_name, "ready"}:
            raise ValueError("Estrutura de tentativa inválida")

        def read_entry(entry, limit):
            # Valida o tipo antes de abrir: entradas não regulares nunca são abertas.
            if directory_fd is None:
                before = (attempt / entry).lstat()
                layout.check_file(before)
                descriptor = os.open(attempt / entry, _READ_FLAGS)
            else:
                before = os.stat(entry, dir_fd=directory_fd, follow_symlinks=False)
                layout.check_file(before)
                descriptor = os.open(entry, _READ_FLAGS, dir_fd=directory_fd)
            try:
                opened = os.fstat(descriptor)
                layout.check_file(opened)
                if _fingerprint(before) != _fingerprint(opened) or opened.st_size > limit:
                    raise ValueError("Arquivo da tentativa inválido")
                parts, remaining = [], limit + 1
                while remaining:
                    part = os.read(descriptor, min(remaining, 1024 * 1024))
                    if not part:
                        break
                    parts.append(part)
                    remaining -= len(part)
                after = os.fstat(descriptor)
            finally:
                os.close(descriptor)
            data = b"".join(parts)
            if len(data) != opened.st_size or len(data) > limit or _fingerprint(after) != _fingerprint(opened):
                raise ValueError("Arquivo da tentativa alterado durante leitura")
            return data

        content = read_entry(name, data_limits().snapshot_bytes)
        manifest = read_entry(manifest_name, 2048)
        marker = read_entry("ready", 2048)
        if marker != manifest:
            raise ValueError("Marcador de tentativa inconsistente")
        return name, content, manifest
    finally:
        if directory_fd is not None:
            os.close(directory_fd)


def _process_running(pid):
    if os.name == "nt":
        return None  # A biblioteca padrão não fornece verificação segura no Windows.
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return None
    return True


def _recover_stale_lock(path):
    """Remove somente uma trava local cujo PID comprovadamente não existe."""
    recovery = path.with_name(path.name + ".recovery")
    try:
        descriptor = os.open(recovery, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return False
    try:
        os.close(descriptor)
        info = path.stat()
        content = path.read_text(encoding="ascii")
        match = re.fullmatch(
            r"pid=([1-9][0-9]*) host=([^\s]+) started=([^\s]+)\n", content
        )
        if match is None or match[2] != socket.gethostname():
            return False
        if _process_running(int(match[1])) is not False:
            return False
        latest = path.stat()
        if (latest.st_dev, latest.st_ino, latest.st_mtime_ns, latest.st_size) != (
            info.st_dev,
            info.st_ino,
            info.st_mtime_ns,
            info.st_size,
        ) or path.read_text(encoding="ascii") != content:
            return False
        path.unlink()
        return True
    except (OSError, UnicodeError):
        return False
    finally:
        recovery.unlink(missing_ok=True)


@contextmanager
def exclusive_run(directory, name, *, recover_stale=True):
    path = _private_directory(directory) / f".{name}.lock"
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as error:
        if not recover_stale or not _recover_stale_lock(path):
            raise RuntimeError("Execução simultânea bloqueada") from error
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(
                f"pid={os.getpid()} host={socket.gethostname()} "
                f"started={datetime.now(UTC).isoformat()}\n"
            )
        yield
    finally:
        path.unlink(missing_ok=True)


def _status(
    directory, name, result, snapshot_id=None, rejected_files=0, inspection_required=0
):
    folder = _private_directory(directory)
    data = {
        "process": name,
        "status": result,
        "at": datetime.now(UTC).isoformat(),
        "snapshot_id": snapshot_id,
        "rejected_files": rejected_files,
        "inspection_required": inspection_required,
    }
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=folder, prefix=".status-", delete=False
        ) as stream:
            temporary = Path(stream.name)
            if os.name != "nt":
                temporary.chmod(0o600)
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, folder / f"{name}.status.json")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class SFTPTransportError(RuntimeError):
    """Códigos seguros para diagnóstico, sem saída ou argumentos do OpenSSH."""

    def __init__(self, stage, code=None):
        super().__init__("Falha de transporte SFTP")
        self.stage = stage
        self.code = code


def _require_sftp_custody():
    """Bloqueia envio até custódia e ciclo de vida do processo serem comprovados."""
    raise SFTPTransportError("custody_unverified")


def _known_program_data():
    shell = ctypes.WinDLL("shell32", winmode=0x800)
    ole = ctypes.WinDLL("ole32", winmode=0x800)
    initialize = ole.CoInitializeEx
    initialize.argtypes = (ctypes.c_void_p, wintypes.DWORD)
    initialize.restype = wintypes.LONG
    uninitialize = ole.CoUninitialize
    uninitialize.argtypes = ()
    uninitialize.restype = None
    release = ole.CoTaskMemFree
    release.argtypes = (ctypes.c_void_p,)
    release.restype = None
    get_path = shell.SHGetKnownFolderPath
    get_path.argtypes = (
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.HANDLE,
        ctypes.POINTER(ctypes.c_void_p),
    )
    get_path.restype = wintypes.LONG
    folder_id = ctypes.create_string_buffer(
        UUID("62AB5D82-FDC1-4DC3-A9DD-070D1D495D97").bytes_le
    )
    value = ctypes.c_void_p()
    status = initialize(None, 2)  # COINIT_APARTMENTTHREADED
    # RPC_E_CHANGED_MODE indica um thread já inicializado em outro apartamento.
    if status < 0 and status & 0xFFFFFFFF != 0x80010106:
        raise SFTPTransportError("environment")
    try:
        # KF_FLAG_DONT_VERIFY: valide a string antes de acessar o caminho retornado.
        if (
            get_path(folder_id, 0x4000, None, ctypes.byref(value)) != 0
            or not value.value
        ):
            raise SFTPTransportError("environment")
        return ctypes.wstring_at(value)
    finally:
        if value.value:
            release(value)
        if status >= 0:
            uninitialize()


def _windows_program_data():
    kernel = ctypes.WinDLL("kernel32", winmode=0x800)
    system = kernel.GetSystemWindowsDirectoryW
    system.argtypes = (wintypes.LPWSTR, wintypes.UINT)
    system.restype = wintypes.UINT
    windows = ctypes.create_unicode_buffer(32768)
    if not 0 < system(windows, len(windows)) < len(windows):
        raise SFTPTransportError("environment")
    drive = Path(windows.value).anchor
    if not re.fullmatch(r"[A-Za-z]:\\", drive):
        raise SFTPTransportError("environment")
    expected = Path(drive) / "ProgramData"
    if _known_program_data().casefold() != str(expected).casefold():
        raise SFTPTransportError("environment")

    drive_type = kernel.GetDriveTypeW
    drive_type.argtypes = (wintypes.LPCWSTR,)
    drive_type.restype = wintypes.UINT
    attributes = kernel.GetFileAttributesW
    attributes.argtypes = (wintypes.LPCWSTR,)
    attributes.restype = wintypes.DWORD
    if drive_type(drive) != 3:  # DRIVE_FIXED
        raise SFTPTransportError("environment")
    for path in (drive, str(expected)):
        flags = attributes(path)
        if (
            flags == 0xFFFFFFFF
            or flags & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not flags & stat.FILE_ATTRIBUTE_DIRECTORY
        ):
            raise SFTPTransportError("environment")
    return str(expected)


class SFTPTransport:
    """Usa o cliente OpenSSH com chave e known_hosts explícitos."""

    def __init__(
        self,
        *,
        host,
        user,
        port,
        key_file,
        known_hosts,
        remote_directory,
        executable="sftp",
        isolated_ssh=False,
        allow_v3=False,
    ):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host) or not re.fullmatch(
            r"[A-Za-z_][A-Za-z0-9_-]*", user
        ):
            raise ValueError("Host ou usuário inválido")
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Porta inválida")
        if (
            not re.fullmatch(r"/[A-Za-z0-9_./-]+", remote_directory)
            or ".." in remote_directory.split("/")
            or remote_directory == "/"
        ):
            raise ValueError("Diretório remoto inválido")
        self.key_file = Path(key_file).expanduser().resolve(strict=True)
        self.known_hosts = Path(known_hosts).expanduser().resolve(strict=True)
        if not self.key_file.is_file() or not self.known_hosts.is_file():
            raise ValueError("Chave ou known_hosts inválido")
        project = Path(__file__).resolve().parents[2]
        if any(
            path == project or project in path.parents
            for path in (self.key_file, self.known_hosts)
        ):
            raise ValueError("Chave e known_hosts devem ficar fora do repositório")
        self.host, self.user, self.port = host, user, port
        self.remote_directory, self.executable = (
            remote_directory.rstrip("/"),
            executable,
        )
        self.isolated_ssh = isolated_ssh
        if type(allow_v3) is not bool:
            raise ValueError("Autorização v3 inválida")
        self.allow_v3 = allow_v3

    def send(self, local_file: Path, snapshot_id: str) -> None:
        if (
            not re.fullmatch(r"[0-9a-f-]{36}", snapshot_id)
            or local_file.name != f"{snapshot_id}.snapshot.json"
        ):
            raise ValueError("Identificador ou arquivo inválido")
        if (
            any(character in str(local_file) for character in ('"', "\n", "\r"))
            or not local_file.is_file()
        ):
            raise ValueError("Caminho local inválido")
        manifest_path = _local_pair(local_file, snapshot_id, allow_v3=self.allow_v3)
        temporary_directory = f"{self.remote_directory}/attempt-{uuid4().hex}"
        remote_snapshot = f"{temporary_directory}/{local_file.name}"
        remote_manifest = remote_snapshot + ".manifest.json"
        # A opção -b usa stdin; sem shell e sem interpolação de credenciais.
        source = local_file.as_posix() if self.isolated_ssh else local_file
        manifest_source = manifest_path.as_posix() if self.isolated_ssh else manifest_path
        batch = (
            f'mkdir "{temporary_directory}"\n'
            f'put "{source}" "{remote_snapshot}"\n'
            f'chmod 0640 "{remote_snapshot}"\n'
            f'put "{manifest_source}" "{remote_manifest}"\n'
            f'chmod 0640 "{remote_manifest}"\n'
            f'put "{manifest_source}" "{temporary_directory}/ready.part"\n'
            f'chmod 0640 "{temporary_directory}/ready.part"\n'
            f'rename "{temporary_directory}/ready.part" "{temporary_directory}/ready"\n'
        )
        known_hosts = (
            f'"{self.known_hosts.as_posix()}"'
            if self.isolated_ssh
            else self.known_hosts
        )
        command = [
            self.executable,
            *(
                [
                    "-F",
                    "none",
                    "-S",
                    str(
                        Path(self.executable).with_name(
                            "ssh.exe" if os.name == "nt" else "ssh"
                        )
                    ),
                    "-o",
                    "GlobalKnownHostsFile=none",
                    "-o",
                    "IdentityAgent=none",
                    "-o",
                    "PreferredAuthentications=publickey",
                ]
                if self.isolated_ssh
                else []
            ),
            "-b",
            "-",
            "-P",
            str(self.port),
            "-i",
            str(self.key_file),
            "-o",
            "BatchMode=yes",
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            f"UserKnownHostsFile={known_hosts}",
            f"{self.user}@{self.host}",
        ]
        process_options = {}
        if self.isolated_ssh:
            binary_directory = Path(self.executable).parent
            if not binary_directory.is_absolute():
                raise SFTPTransportError("environment")
            environment = {"PATH": str(binary_directory)}
            if os.name == "nt":
                windows_directory = str(binary_directory.parent.parent)
                try:
                    environment.update(
                        SystemRoot=windows_directory,
                        WINDIR=windows_directory,
                        ProgramData=_windows_program_data(),
                    )
                except OSError as error:
                    raise SFTPTransportError(
                        "environment", getattr(error, "winerror", None) or error.errno
                    ) from None
            process_options.update(cwd=binary_directory, env=environment, shell=False)
        # Não iniciar OpenSSH enquanto não for possível manter a custódia dos
        # bytes validados até o encerramento confirmado de toda a árvore.
        _require_sftp_custody()
        try:
            result = subprocess.run(
                command,
                input=batch,
                text=True,
                capture_output=True,
                check=False,
                timeout=300,
                **process_options,
            )
        except subprocess.TimeoutExpired:
            raise SFTPTransportError("timeout") from None
        except OSError as error:
            raise SFTPTransportError(
                "os_error", getattr(error, "winerror", None) or error.errno
            ) from None
        if result.returncode:
            raise SFTPTransportError("exit", result.returncode)


def _publish_and_send(snapshot, transport, output_directory, *, allow_v3=False):
    path = None
    try:
        path = write_snapshot(snapshot, output_directory, **({'allow_v3': True} if allow_v3 else {}))
        _local_pair(path, snapshot["snapshot_id"], create=True, allow_v3=allow_v3)
    except Exception:
        _status(
            output_directory,
            "sender",
            "failed",
            snapshot["snapshot_id"] if path is not None else None,
        )
        raise
    # Registrar antes de chamar o transporte, inclusive para interrupções.
    _status(output_directory, "sender", "reconciliation_required", snapshot["snapshot_id"])
    transport.send(path, snapshot["snapshot_id"])
    _status(output_directory, "sender", "published_unconfirmed", snapshot["snapshot_id"])
    return path


def send_snapshot(connection, transport: Transport, output_directory, *, extract=None, approved_companies=None):
    """Extrai, publica localmente e envia; conexão é fornecida pelo chamador."""
    scope = executable_extraction_scope(approved_companies)
    with exclusive_run(output_directory, "sender"):
        previous = _sender_status(_private_directory(output_directory))
        if previous is None and any(Path(output_directory).glob("*.snapshot.json")):
            raise RuntimeError("Snapshot sem status exige reconciliação")
        if previous is not None:
            status = previous[0]
            if (status["status"] in {"reconciliation_required", "published_unconfirmed"}
                    or (status["status"] == "failed" and status.get("snapshot_id"))):
                raise RuntimeError("Envio pendente de reconciliação")
        try:
            snapshot = (
                extract(connection)
                if extract is not None
                else extract_snapshot(connection, approved_companies=scope)
            )
            validate_snapshot(snapshot)
            if {row["codi_emp"] for row in snapshot["companies"]} != set(scope):
                raise ValueError("Snapshot incompatível com escopo aprovado")
        except Exception:
            _status(output_directory, "sender", "failed")
            raise
        return _publish_and_send(snapshot, transport, output_directory)


def _sender_status(directory):
    path = directory / "sender.status.json"
    if not path.exists():
        return None
    if path.is_symlink() or path.stat().st_size > 4096:
        raise ValueError("Status do remetente inválido")
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict) or data.get("status") not in {"sent", "failed", "published_unconfirmed", "reconciliation_required"}:
        raise ValueError("Status do remetente inválido")
    snapshot_id = data.get("snapshot_id")
    if snapshot_id is not None and (
        type(snapshot_id) is not str or not re.fullmatch(r"[0-9a-f-]{36}", snapshot_id)
    ):
        raise ValueError("Status do remetente inválido")
    try:
        at = datetime.fromisoformat(data["at"])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("Status do remetente inválido") from error
    if at.tzinfo is None:
        raise ValueError("Status do remetente inválido")
    return data, at.astimezone(UTC)


def run_daily_sender(
    connection_factory,
    transport: Transport,
    output_directory,
    *,
    extract,
    state_guard=nullcontext,
    read_pending=read_snapshot_file,
    recover_stale=True,
    expected_snapshot_version=None,
    snapshot_guard=None,
    allow_v3=False,
):
    """Executa uma carga por dia UTC e reenvia o arquivo de falha antes de extrair."""
    directory = _private_directory(output_directory)
    with (
        exclusive_run(directory, "sender", recover_stale=recover_stale),
        state_guard(directory) as proceed,
    ):
        if proceed is False:
            return None
        previous = _sender_status(directory)
        if previous is None and any(directory.glob("*.snapshot.json")):
            raise RuntimeError("Snapshot sem status exige reconciliação")
        if previous is not None:
            status, at = previous
            if status["status"] == "reconciliation_required":
                raise RuntimeError("Envio pendente de reconciliação; reenvio automático bloqueado")
            # Publicado e ainda não confirmado conta como a carga do dia: não reenviar
            # nem extrair de novo. A pendência local permanece até a reconciliação.
            if status["status"] in {"sent", "published_unconfirmed"} and at.date() == datetime.now(UTC).date():
                if expected_snapshot_version is not None:
                    snapshot_id = status.get("snapshot_id")
                    if not snapshot_id:
                        raise ValueError("Versão do envio anterior não comprovada")
                    prior = read_pending(directory / f"{snapshot_id}.snapshot.json")
                    if snapshot_guard is not None:
                        snapshot_guard(prior)
                    if prior["snapshot_id"] != snapshot_id or prior["version"] != expected_snapshot_version:
                        raise ValueError("Versão do envio anterior divergente")
                return None
            if status["status"] == "published_unconfirmed":
                raise RuntimeError("Publicação pendente de reconciliação")
            # Registros legados não distinguem falha antes ou depois da publicação.
            if status["status"] == "failed" and status.get("snapshot_id"):
                raise RuntimeError("Falha anterior com resultado remoto incerto; reconciliação necessária")
        try:
            with connection_factory() as connection:
                snapshot = extract(connection)
                if snapshot_guard is not None:
                    snapshot_guard(snapshot)
                if expected_snapshot_version is not None and snapshot.get("version") != expected_snapshot_version:
                    raise ValueError("Versão extraída divergente")
        except Exception:
            _status(directory, "sender", "failed")
            raise
        return _publish_and_send(snapshot, transport, directory, allow_v3=allow_v3)


def _quarantine_directory(control):
    folder = control / ".quarantine"
    folder.mkdir(mode=0o700, exist_ok=True)
    info = folder.lstat()
    if incidents._is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise ValueError("Quarentena inválida")
    if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("Permissões da quarentena inválidas")
    return folder


def _inbox_identity(inbox):
    info = inbox.stat()
    return f"{info.st_dev}:{info.st_ino}/"


def _entry_identity(path, info):
    return _inbox_identity(path.parent) + json.dumps(_fingerprint(info))


def _rename_identity(info):
    # O rename pode alterar ctime; os demais campos devem continuar iguais.
    stable = _fingerprint(info) if os.name == "nt" else _fingerprint(info)[:-1]
    return json.dumps((info.st_dev, stat.S_IFMT(info.st_mode), stable))


def _flush_rename(*directories):
    if os.name != "nt":
        for directory in directories:
            descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)


def _quarantine(control, path, incident):
    """Move ou confirma somente a entrada vinculada à intenção persistida."""
    expected = f"{path.name}.{incident['event_id'].replace('-', '')}.invalid"
    if (
        incident["destination"] != expected
        or not re.fullmatch(r"[0-9a-f]{32}", incident["event_id"].replace("-", ""))
        or not (incident["entry_identity"] or "").startswith(
            _inbox_identity(path.parent)
        )
    ):
        return False
    folder = _quarantine_directory(control)
    destination = folder / expected
    source = incidents._entry(path)
    target = incidents._entry(destination)
    if target is None and source is not None:
        if (
            not (stat.S_ISREG(source.st_mode) or stat.S_ISLNK(source.st_mode))
            or _entry_identity(path, source) != incident["entry_identity"]
        ):
            return False
        try:
            os.replace(path, destination)
        except FileNotFoundError:
            return False
        except OSError as error:
            if error.errno == errno.EXDEV:
                raise RuntimeError("Quarentena em outro ponto de montagem") from None
            raise
        target = incidents._entry(destination)
        source = incidents._entry(path)
    if (
        source is not None
        or target is None
        or not target.st_ino
        or _rename_identity(target) != incident["rename_identity"]
    ):
        return False
    _flush_rename(path.parent, folder, control)
    after = incidents._entry(destination)
    if (
        incidents._entry(path) is not None
        or after is None
        or _fingerprint(after) != _fingerprint(target)
    ):
        return False
    incidents.confirm_quarantine(
        control, event_id=incident["event_id"], rename_identity=_rename_identity(after)
    )
    return True


def _record_inspection(path, layout, info):
    incidents.record_incident(
        layout.control,
        event_type="inspection_required",
        file_name=path.name,
        reason_code="unsafe_entry",
        entry_identity=_entry_identity(path, info),
    )


def _recover_quarantines(layout, counters, pending):
    blocked = set()
    for incident in pending:
        name = incident["file_name"]
        if not incidents.is_snapshot_name(name):
            raise ValueError("Nome de snapshot inválido no histórico")
        if _quarantine(layout.control, layout.inbox / name, incident):
            counters["rejected"] += 1
        else:
            blocked.add(name)
            counters["inspection"] += 1
    return blocked


_REJECTABLE = (ValueError, OSError, UnicodeError, RecursionError)


def _received_or_reject(path, layout, counters):
    """Retorna dados validados, ou contabiliza a rejeição de forma controlada."""
    before = incidents._entry(path)
    if before is None:
        return None
    # O emissor publica o nome por hard link e remove apenas seu temporário.
    # Durante essa janela, aguardar a próxima varredura, sem quarentena.
    manifest_info = incidents._entry(_manifest_path(path))
    if manifest_info is None:
        counters["inspection"] += 1
        return None
    if os.name != "nt" and (before.st_nlink != 1 or manifest_info.st_nlink != 1):
        return None
    try:
        return _read_received(path, layout, before)
    except FileNotFoundError:
        return None  # Removido pelo remetente entre a listagem e a leitura.
    except NonRegularEntry:
        info = incidents._entry(path)
        if info is not None:
            _record_inspection(path, layout, info)
        counters["inspection"] += 1  # Não é movido nem apagado automaticamente.
        return None
    except _REJECTABLE:
        info = incidents._entry(path)
        if info is None:
            return None
        if (
            not os.path.samestat(before, info)
            or stat.S_IFMT(before.st_mode) != stat.S_IFMT(info.st_mode)
            or not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode))
        ):
            _record_inspection(path, layout, info)
            counters["inspection"] += 1
            return None
        event_id = incidents.record_incident(
            layout.control,
            event_type="rejected",
            file_name=path.name,
            reason_code="invalid_snapshot",
            entry_identity=_entry_identity(path, info),
            rename_identity=_rename_identity(info),
        )
        confirmed = _quarantine(
            layout.control, path, incidents.quarantine_plan(layout.control, event_id)
        )
        counters["rejected" if confirmed else "inspection"] += 1
        return None


def _import_scope(authorized_companies):
    """Escopo multiempresa confiável do receptor (parâmetro ou IBD_IMPORT_COMPANIES); None = legado."""
    if authorized_companies is None:
        authorized_companies = os.environ.get("IBD_IMPORT_COMPANIES")
        if authorized_companies is None or not authorized_companies.strip():
            return None
    return frozenset(parse_extraction_companies(authorized_companies))


def import_inbox(inbox_directory, database, *, authorized_companies=None):
    """Importa arquivos publicados; o SQLite preserva o último conjunto válido.

    Com escopo multiempresa configurado no receptor, cada snapshot atualiza somente as suas
    empresas (todas dentro do escopo) e preserva as demais; sem escopo, vale a substituição integral legada.
    """
    allow_v3 = snapshot_v3_enabled()
    scope = _import_scope(authorized_companies)
    layout = receiver_layout(inbox_directory)
    db = database_path(database)
    with exclusive_run(layout.control, "receiver"):
        imported = 0
        counters = {"rejected": 0, "inspection": 0}
        # Preserve o status anterior quando o histórico não pode ser aberto.
        # Em especial, uma tentativa antes do provisionamento não deixa vestígios.
        pending = incidents.pending_quarantines(layout.control)
        try:
            blocked = _recover_quarantines(layout, counters, pending)
            # Falhas de ambiente não podem virar rejeição permanente de uma tentativa.
            if not db.parent.is_dir():
                raise ValueError("Diretório do SQLite não existe")
            _sqlite_read_gid()
            candidates = []
            custody = None
            for path in sorted(layout.inbox.iterdir()):
                if not path.name.startswith("attempt-"):
                    continue  # Entradas fora do protocolo não são elegíveis.
                if not _ATTEMPT_NAME.fullmatch(path.name):
                    counters["inspection"] += 1  # Nome não seguro: não vira caminho de custódia.
                    continue
                if custody is None:
                    custody = _custody_root(layout)
                target = custody / path.name
                state = _custody_state(target)
                if state in _TERMINAL_STATES:
                    continue
                if state is None:
                    outcome = _take_custody(layout, custody, path)
                    if outcome in ("rejected", "inspection"):
                        counters[outcome] += 1
                    if outcome != "copied":
                        continue
                    state = "copied"
                try:
                    data, verified_sha256 = _read_custody(target, allow_v3=allow_v3)
                except _REJECTABLE:
                    _custody_record(target, "rejected", reason="invalid_snapshot")
                    counters["rejected"] += 1
                    continue
                if state == "copied":
                    _custody_record(target, "validated", snapshot_id=data["snapshot_id"],
                                    sha256=verified_sha256, version=data["version"])
                else:
                    record = json.loads((target / "validated.json").read_bytes())
                    if record.get("sha256") != verified_sha256 or record.get("snapshot_id") != data["snapshot_id"]:
                        _custody_record(target, "rejected", reason="custody_changed")
                        counters["rejected"] += 1
                        continue
                receipt_directory = os.environ.get('IBD_CUSTODY_RECEIPTS_DIR')
                if receipt_directory:
                    from integracao_bd_dominio import custody_receipts
                    manifest_bytes = (target / (data['snapshot_id'] + '.snapshot.json.manifest.json')).read_bytes()
                    custody_receipts.publish(receipt_directory, path.name, data['snapshot_id'],
                                             verified_sha256, hashlib.sha256(manifest_bytes).hexdigest())
                generated = datetime.fromisoformat(data["generated_at"])
                candidates.append((generated, path.name, target, data, verified_sha256))
            for _, _, target, data, verified_sha256 in sorted(candidates, key=lambda item: (item[0], item[1])):
                recorded = recorded_sha256(db, data["snapshot_id"])
                if recorded is not None:
                    if hmac.compare_digest(recorded, verified_sha256):
                        # Reenvio equivalente, ou recuperação após commit sem registro local.
                        _custody_record(target, "duplicate", snapshot_id=data["snapshot_id"])
                    else:
                        _custody_record(target, "rejected", reason="uuid_hash_conflict",
                                        snapshot_id=data["snapshot_id"])
                        counters["rejected"] += 1
                    continue
                current = load_snapshot(db, allow_v3=allow_v3)
                if (
                    scope is None
                    and current is not None
                    and data["snapshot_id"] != current["snapshot_id"]
                ):
                    candidate_time = datetime.fromisoformat(data["generated_at"])
                    stale = False
                    if timestamp_is_future(current["generated_at"]):
                        floor = datetime.fromisoformat(
                            current["imported_at"]
                        ) - timedelta(seconds=data_limits().future_seconds)
                        stale = candidate_time < floor
                    else:
                        stale = candidate_time <= datetime.fromisoformat(
                            current["generated_at"]
                        )
                    if stale:
                        _custody_record(target, "superseded", snapshot_id=data["snapshot_id"])
                        continue
                try:
                    if scope is None:
                        changed = import_snapshot(db, data, verified_sha256=verified_sha256, allow_v3=allow_v3)
                    else:
                        changed = import_company_snapshot(
                            db, data, authorized_companies=scope,
                            verified_sha256=verified_sha256, allow_v3=allow_v3)
                except SnapshotRejected as error:
                    if error.reason == "stale_snapshot" and scope is not None:
                        _custody_record(target, "superseded", snapshot_id=data["snapshot_id"])
                        continue
                    # Recusa determinística dos mesmos bytes: não repetir a cada ciclo.
                    # Ambiente, versão do SQLite ou programação seguem como falha.
                    _custody_record(target, "rejected", reason=error.reason,
                                    snapshot_id=data["snapshot_id"])
                    counters["rejected"] += 1
                    continue
                except Exception:
                    try:
                        from integracao_bd_dominio.snapshots import record_import_failure
                        record_import_failure(db)
                    except Exception:
                        pass  # O erro original de importação tem precedência.
                    raise
                # O commit SQLite já ocorreu; uma falha aqui é recuperada como duplicata.
                _custody_record(target, "imported" if changed else "duplicate",
                                snapshot_id=data["snapshot_id"])
                if changed:
                    imported += 1
        except Exception:
            _status(layout.control, "receiver", "failed")
            raise
        current = load_snapshot(db, allow_v3=allow_v3)
        problems = counters["rejected"] + counters["inspection"]
        if counters["rejected"]:
            try:
                from integracao_bd_dominio.snapshots import record_import_failure
                record_import_failure(db)
            except Exception:
                pass  # O status privado do receptor ainda registra a rejeição.
        _status(
            layout.control,
            "receiver",
            "imported_with_rejections"
            if imported and problems
            else (
                "imported" if imported else ("rejected" if problems else "unchanged")
            ),
            current["snapshot_id"] if current else None,
            rejected_files=counters["rejected"],
            inspection_required=counters["inspection"],
        )
        return imported


def main():
    parser = argparse.ArgumentParser(
        description="Importação local de snapshots recebidos"
    )
    parser.add_argument("--inbox", required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--empresas", help="Escopo autorizado do receptor (ex.: 6,7,8); ativa importação por empresa")
    args = parser.parse_args()
    try:
        count = import_inbox(args.inbox, args.database, authorized_companies=args.empresas)
    except (ValueError, OSError, RuntimeError, sqlite3.Error, RecursionError):
        parser.exit(1, "Importação local falhou; último conjunto válido preservado.\n")
    print(f"Snapshots novos importados: {count}")


if __name__ == "__main__":
    main()
