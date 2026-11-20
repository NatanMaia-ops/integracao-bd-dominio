"""Orquestração local de envio e importação, sem abrir conexões por si só."""

import argparse
import ctypes
import errno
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
from uuid import UUID

from integracao_bd_dominio import incidents
from integracao_bd_dominio.extractor import extract_snapshot, write_snapshot
from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio.snapshots import (
    _sqlite_read_gid,
    database_path,
    import_snapshot,
    load_snapshot,
    read_snapshot_file,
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
    return ReceiverLayout(inbox, control, file_uid, shared_gid)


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


def _read_received(path, layout, before):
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
    data = validate_snapshot(json.loads(content))
    if path.name != f"{data['snapshot_id']}.snapshot.json":
        raise ValueError("Nome do snapshot inconsistente")
    return data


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
        remote_final = f"{self.remote_directory}/{local_file.name}"
        remote_temporary = f"{remote_final}.part"
        # A opção -b usa stdin; sem shell e sem interpolação de credenciais.
        source = local_file.as_posix() if self.isolated_ssh else local_file
        batch = f'put "{source}" "{remote_temporary}"\nrename "{remote_temporary}" "{remote_final}"\n'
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


def _publish_and_send(snapshot, transport, output_directory):
    path = None
    try:
        path = write_snapshot(snapshot, output_directory)
        transport.send(path, snapshot["snapshot_id"])
    except Exception:
        _status(
            output_directory,
            "sender",
            "failed",
            snapshot["snapshot_id"] if path is not None else None,
        )
        raise
    _status(output_directory, "sender", "sent", snapshot["snapshot_id"])
    return path


def send_snapshot(connection, transport: Transport, output_directory, *, extract=None):
    """Extrai, publica localmente e envia; conexão é fornecida pelo chamador."""
    with exclusive_run(output_directory, "sender"):
        try:
            snapshot = (
                extract(connection)
                if extract is not None
                else extract_snapshot(connection)
            )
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
    if not isinstance(data, dict) or data.get("status") not in {"sent", "failed"}:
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
        if previous is not None:
            status, at = previous
            if status["status"] == "sent" and at.date() == datetime.now(UTC).date():
                return None
            if status["status"] == "failed" and status.get("snapshot_id"):
                snapshot_id = status["snapshot_id"]
                if not re.fullmatch(r"[0-9a-f-]{36}", snapshot_id):
                    raise ValueError("Identificador pendente inválido")
                path = directory / f"{snapshot_id}.snapshot.json"
                data = read_pending(path)
                if data["snapshot_id"] != snapshot_id:
                    raise ValueError("Snapshot pendente inválido")
                try:
                    transport.send(path, snapshot_id)
                except Exception:
                    _status(directory, "sender", "failed", snapshot_id)
                    raise
                _status(directory, "sender", "sent", snapshot_id)
                return path
        try:
            with connection_factory() as connection:
                snapshot = extract(connection)
        except Exception:
            _status(directory, "sender", "failed")
            raise
        return _publish_and_send(snapshot, transport, directory)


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


def import_inbox(inbox_directory, database):
    """Importa arquivos publicados; o SQLite preserva o último conjunto válido."""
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
            candidates = []
            for path in sorted(layout.inbox.glob("*.snapshot.json")):
                if path.name in blocked:
                    continue
                if not incidents.is_snapshot_name(path.name):
                    # Não persistir nomes livres enviados por terceiros.
                    counters["inspection"] += 1
                    continue
                data = _received_or_reject(path, layout, counters)
                if data is not None:
                    generated = datetime.fromisoformat(data["generated_at"])
                    candidates.append((generated, path))
            for _, path in sorted(candidates):
                # Nova leitura completa: o arquivo pode ter mudado desde a ordenação.
                data = _received_or_reject(path, layout, counters)
                if data is None:
                    continue
                current = load_snapshot(db)
                if (
                    current is not None
                    and data["snapshot_id"] != current["snapshot_id"]
                ):
                    candidate_time = datetime.fromisoformat(data["generated_at"])
                    if timestamp_is_future(current["generated_at"]):
                        floor = datetime.fromisoformat(
                            current["imported_at"]
                        ) - timedelta(seconds=data_limits().future_seconds)
                        if candidate_time < floor:
                            continue
                    elif candidate_time <= datetime.fromisoformat(
                        current["generated_at"]
                    ):
                        continue
                if import_snapshot(db, data):
                    imported += 1
        except Exception:
            _status(layout.control, "receiver", "failed")
            raise
        current = load_snapshot(db)
        problems = counters["rejected"] + counters["inspection"]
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
    args = parser.parse_args()
    try:
        count = import_inbox(args.inbox, args.database)
    except (ValueError, OSError, RuntimeError, sqlite3.Error, RecursionError):
        parser.exit(1, "Importação local falhou; último conjunto válido preservado.\n")
    print(f"Snapshots novos importados: {count}")


if __name__ == "__main__":
    main()
