"""Orquestração local de envio e importação, sem abrir conexões por si só."""

import argparse
import json
import os
import re
import socket
import sqlite3
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from integracao_bd_dominio.extractor import extract_snapshot, write_snapshot
from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio.snapshots import (
    database_path,
    import_snapshot,
    load_snapshot,
    read_snapshot_file,
    timestamp_is_future,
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


def _trusted_inbox(directory):
    raw = Path(directory).expanduser()
    if raw.is_symlink():
        raise ValueError("Diretório de entrada não pode ser link simbólico")
    inbox = _private_directory(raw)
    if os.name != "nt":
        info = inbox.stat()
        if info.st_uid != _expected_inbox_uid() or info.st_mode & 0o027:
            raise ValueError("Proprietário ou permissões do inbox inválidos")
    return inbox


def _trusted_file(path, owner_uid):
    if path.is_symlink():
        raise ValueError("Link simbólico no diretório de entrada")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Arquivo de entrada não é regular")
    if os.name != "nt" and (
        info.st_uid != owner_uid or info.st_mode & 0o027 or info.st_nlink != 1
    ):
        raise ValueError("Proprietário ou permissões do snapshot inválidos")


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
def exclusive_run(directory, name):
    path = _private_directory(directory) / f".{name}.lock"
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as error:
        if not _recover_stale_lock(path):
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


def _status(directory, name, result, snapshot_id=None, rejected_files=0):
    folder = _private_directory(directory)
    data = {
        "process": name,
        "status": result,
        "at": datetime.now(UTC).isoformat(),
        "snapshot_id": snapshot_id,
        "rejected_files": rejected_files,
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
        batch = f'put "{local_file}" "{remote_temporary}"\nrename "{remote_temporary}" "{remote_final}"\n'
        command = [
            self.executable,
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
            f"UserKnownHostsFile={self.known_hosts}",
            f"{self.user}@{self.host}",
        ]
        try:
            result = subprocess.run(
                command,
                input=batch,
                text=True,
                capture_output=True,
                check=False,
                timeout=300,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise RuntimeError("Falha de transporte SFTP") from None
        if result.returncode:
            raise RuntimeError("Falha de transporte SFTP")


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
    connection_factory, transport: Transport, output_directory, *, extract
):
    """Executa uma carga por dia UTC e reenvia o arquivo de falha antes de extrair."""
    directory = _private_directory(output_directory)
    with exclusive_run(directory, "sender"):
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
                data = read_snapshot_file(path)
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


def _quarantine(inbox, path):
    if not path.is_file() and not path.is_symlink():
        raise ValueError("Entrada não regular requer inspeção manual")
    folder = inbox / ".quarantine"
    if folder.is_symlink():
        raise ValueError("Quarentena inválida")
    folder.mkdir(mode=0o700, exist_ok=True)
    if os.name != "nt":
        info = folder.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Permissões da quarentena inválidas")
    destination = folder / f"{path.name}.{uuid4().hex}.invalid"
    os.replace(path, destination)


def import_inbox(inbox_directory, database):
    """Importa arquivos publicados; o SQLite preserva o último conjunto válido."""
    inbox = _trusted_inbox(inbox_directory)
    db = database_path(database)
    with exclusive_run(inbox, "receiver"):
        imported = 0
        rejected = 0
        try:
            candidates = []
            for path in inbox.glob("*.snapshot.json"):
                try:
                    _trusted_file(
                        path, _expected_inbox_uid() if os.name != "nt" else None
                    )
                    data = read_snapshot_file(path)
                    if path.name != f"{data['snapshot_id']}.snapshot.json":
                        raise ValueError("Nome do snapshot inconsistente")
                except (ValueError, OSError, UnicodeError, RecursionError):
                    _quarantine(inbox, path)
                    rejected += 1
                    continue
                candidates.append((datetime.fromisoformat(data["generated_at"]), path))
            for _, path in sorted(candidates):
                _trusted_file(path, _expected_inbox_uid() if os.name != "nt" else None)
                data = read_snapshot_file(path)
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
            _status(inbox, "receiver", "failed")
            raise
        current = load_snapshot(db)
        _status(
            inbox,
            "receiver",
            "imported_with_rejections"
            if imported and rejected
            else (
                "imported" if imported else ("rejected" if rejected else "unchanged")
            ),
            current["snapshot_id"] if current else None,
            rejected_files=rejected,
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
