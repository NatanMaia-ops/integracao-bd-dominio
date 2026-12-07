import ctypes
import json
import os
import stat
import subprocess
import traceback
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from integracao_bd_dominio import sync
from integracao_bd_dominio.extractor import write_snapshot as _write_snapshot
from integracao_bd_dominio.incidents import initialize_history
from integracao_bd_dominio.snapshots import load_snapshot
from integracao_bd_dominio.stored_data import StoredSource

# Em POSIX, a custódia exige identidade SFTP separada (modo compartilhado, que depende
# de chown/root); sem ela o receptor recusa a importação por desenho.
custody_platform = pytest.mark.skipif(
    os.name != "nt",
    reason="Custódia POSIX exige modo compartilhado com identidade SFTP separada (root/Docker)",
)


def sample(**changes):
    data = {
        "snapshot_id": str(uuid4()),
        "version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "companies": [{"codi_emp": 1, "nome_emp": "Empresa Fictícia"}],
        "employees": [
            {
                "codi_emp": 1,
                "i_empregados": 2,
                "i_filiais": 3,
                "nome": "Pessoa Fictícia",
                "situacao_funcional": "desconhecida",
            }
        ],
        "vacations": [],
        "certificates": [],
    }
    data.update(changes)
    return data


def write_snapshot(data, directory):
    path = _write_snapshot(data, directory)
    sync._local_pair(path, data["snapshot_id"], create=True)
    return path


def publish_attempt(inbox, local_file, *, ready=True):
    """Publica o par como o sender: diretório de tentativa próprio e marcador por último."""
    folder = inbox / ("attempt-" + uuid4().hex)
    folder.mkdir(mode=0o700)
    target = folder / local_file.name
    target.write_bytes(local_file.read_bytes())
    sync._manifest_path(target).write_bytes(sync._manifest_path(local_file).read_bytes())
    if ready:
        (folder / "ready").write_bytes(sync._manifest_path(local_file).read_bytes())
    for entry in folder.iterdir():
        entry.chmod(0o600)
    return target


def receiver_with_state(tmp_path, monkeypatch):
    inbox, control = tmp_path / "inbox", tmp_path / "control"
    inbox.mkdir(mode=0o700)
    control.mkdir(mode=0o700)
    monkeypatch.setenv("IBD_RECEIVER_STATE_DIR", str(control))
    initialize_history(control)
    return inbox, control


def test_sftp_requires_host_key_key_and_atomic_rename(tmp_path, monkeypatch):
    # Testa apenas a montagem do protocolo com subprocesso simulado.
    monkeypatch.setattr(sync, "_require_sftp_custody", lambda: None)
    key = tmp_path / "id_ed25519"
    known = tmp_path / "known_hosts"
    key.write_text("synthetic")
    known.write_text("synthetic")
    transport = sync.SFTPTransport(
        host="vps.example",
        user="ibd",
        port=22,
        key_file=key,
        known_hosts=known,
        remote_directory="/srv/ibd/inbox",
    )
    data = sample()
    local = write_snapshot(data, tmp_path)
    calls = []
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda args, **kwargs: calls.append((args, kwargs)) or MagicMock(returncode=0),
    )
    transport.send(local, data["snapshot_id"])
    args, kwargs = calls[0]
    assert "StrictHostKeyChecking=yes" in args
    assert f"UserKnownHostsFile={known}" in args
    assert "BatchMode=yes" in args
    assert "-i" in args and str(key) in args
    lines = kwargs["input"].splitlines()
    assert len(lines) == 8
    attempt = lines[0][len('mkdir "'):-1]
    assert lines[0].startswith('mkdir "/srv/ibd/inbox/attempt-') and len(attempt.rsplit("/", 1)[1]) == 40
    assert lines[1] == f'put "{local}" "{attempt}/{local.name}"'
    assert lines[3].startswith("put ") and lines[3].endswith(f'"{attempt}/{local.name}.manifest.json"')
    assert lines[5].endswith(f'"{attempt}/ready.part"')
    # O marcador é publicado por último, por rename; nenhum nome final fora da tentativa.
    assert lines[7] == f'rename "{attempt}/ready.part" "{attempt}/ready"'
    assert all(attempt in line for line in lines)
    assert not any(line.split()[0] in {"ln", "rm", "rmdir"} for line in lines)
    assert kwargs["capture_output"] is True


@pytest.mark.skipif(os.name != "nt", reason="Ambiente nativo do Windows")
def test_isolated_sftp_uses_only_approved_windows_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "_require_sftp_custody", lambda: None)
    key, known = tmp_path / "id_ed25519", tmp_path / "known_hosts"
    key.touch()
    known.touch()
    windows = tmp_path / "Windows"
    directory = windows / "System32" / "OpenSSH"
    program_data = sync._windows_program_data()
    for name in ("ProgramData", "HOME", "APPDATA", "SSH_AUTH_SOCK", "IBD_DB_PASSWORD"):
        monkeypatch.setenv(name, r"Z:\fixture-nao-herdar")
    execute = MagicMock(return_value=MagicMock(returncode=0))
    monkeypatch.setattr(subprocess, "run", execute)
    transport = sync.SFTPTransport(
        host="lab.example",
        user="ibd",
        port=22,
        key_file=key,
        known_hosts=known,
        remote_directory="/incoming",
        executable=str(directory / "sftp.exe"),
        isolated_ssh=True,
    )
    data = sample()
    transport.send(write_snapshot(data, tmp_path), data["snapshot_id"])
    command = execute.call_args.args[0]
    options = execute.call_args.kwargs
    assert options["env"] == {
        "PATH": str(directory),
        "SystemRoot": str(windows),
        "WINDIR": str(windows),
        "ProgramData": program_data,
    }
    assert options["cwd"] == directory
    assert options["shell"] is False
    assert command[0] == str(directory / "sftp.exe")
    assert command[command.index("-S") + 1] == str(directory / "ssh.exe")


@pytest.mark.skipif(os.name != "nt", reason="Formato e atributos nativos do Windows")
@pytest.mark.parametrize(
    ("candidate", "drive_type", "flags"),
    [
        (r"\\server\share", 3, stat.FILE_ATTRIBUTE_DIRECTORY),
        (r"C:\Users\Public", 3, stat.FILE_ATTRIBUTE_DIRECTORY),
        (r"D:\ProgramData", 3, stat.FILE_ATTRIBUTE_DIRECTORY),
        ("ProgramData", 3, stat.FILE_ATTRIBUTE_DIRECTORY),
        (r"C:\ProgramData", 4, stat.FILE_ATTRIBUTE_DIRECTORY),
        (r"C:\ProgramData", 3, stat.FILE_ATTRIBUTE_REPARSE_POINT),
        (r"C:\ProgramData", 3, stat.FILE_ATTRIBUTE_NORMAL),
        (r"C:\ProgramData", 3, 0xFFFFFFFF),
    ],
)
def test_program_data_rejects_substitutes_and_redirection(
    monkeypatch, candidate, drive_type, flags
):
    def system_directory(buffer, _size):
        buffer.value = r"C:\Windows"
        return len(buffer.value)

    kernel = MagicMock()
    kernel.GetSystemWindowsDirectoryW.side_effect = system_directory
    kernel.GetDriveTypeW.return_value = drive_type
    kernel.GetFileAttributesW.side_effect = [stat.FILE_ATTRIBUTE_DIRECTORY, flags]
    monkeypatch.setattr(sync.ctypes, "WinDLL", lambda *a, **kw: kernel)
    monkeypatch.setattr(sync, "_known_program_data", lambda: candidate)
    with pytest.raises(sync.SFTPTransportError) as caught:
        sync._windows_program_data()
    assert caught.value.stage == "environment"
    if candidate != r"C:\ProgramData" or drive_type != 3:
        kernel.GetFileAttributesW.assert_not_called()


@pytest.mark.skipif(os.name != "nt", reason="Chamadas Win32 do transporte Windows")
@pytest.mark.parametrize(
    ("com_status", "folder_status", "folder_value", "expected_code"),
    [
        pytest.param(-2147467259, 0, None, None, id="com-failure"),
        pytest.param(0, None, None, 5, id="native-os-error"),
        pytest.param(0, -2147024891, None, None, id="failed-hresult"),
        pytest.param(0, -2147024891, "", None, id="failed-hresult-with-buffer"),
        pytest.param(0, 0, None, None, id="success-with-null-pointer"),
        pytest.param(0, 0, "", None, id="success-with-empty-path"),
        pytest.param(0, 0, r"Z:\fixture-private", None, id="success-with-invalid-path"),
    ],
)
def test_native_program_data_failure_stops_before_subprocess(
    tmp_path,
    monkeypatch,
    capsys,
    com_status,
    folder_status,
    folder_value,
    expected_code,
):
    sensitive = ("fixture-private", "fixture-argument", "fixture-key", "fixture-record")
    directory = tmp_path / "OpenSSH"
    key, known_hosts = tmp_path / "fixture-key", tmp_path / "known_hosts"
    key.touch()
    known_hosts.touch()
    snapshot_id = str(uuid4())
    local = write_snapshot(sample(snapshot_id=snapshot_id), tmp_path)
    transport = sync.SFTPTransport(
        host="lab.example",
        user="ibd",
        port=22,
        key_file=key,
        known_hosts=known_hosts,
        remote_directory="/fixture-argument",
        executable=str(directory / "sftp.exe"),
        isolated_ssh=True,
    )

    def system_directory(buffer, _size):
        buffer.value = r"C:\Windows"
        return len(buffer.value)

    result_buffer = (
        ctypes.create_unicode_buffer(folder_value) if folder_value is not None else None
    )

    def get_folder(_folder_id, _flags, _token, output):
        if folder_status is None:
            raise OSError(5, " ".join(sensitive))
        if result_buffer is not None:
            ctypes.cast(output, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(
                result_buffer
            )
        return folder_status

    kernel = MagicMock()
    kernel.GetSystemWindowsDirectoryW.side_effect = system_directory
    shell = MagicMock()
    shell.SHGetKnownFolderPath.side_effect = get_folder
    ole = MagicMock()
    ole.CoInitializeEx.return_value = com_status
    libraries = {"kernel32": kernel, "shell32": shell, "ole32": ole}
    monkeypatch.setattr(sync.ctypes, "WinDLL", lambda name, **_: libraries[name])
    execute = MagicMock()
    monkeypatch.setattr(subprocess, "run", execute)

    with pytest.raises(sync.SFTPTransportError) as caught:
        transport.send(local, snapshot_id)

    execute.assert_not_called()
    kernel.GetDriveTypeW.assert_not_called()
    kernel.GetFileAttributesW.assert_not_called()
    assert shell.SHGetKnownFolderPath.call_count == (0 if com_status < 0 else 1)
    assert ole.CoUninitialize.call_count == (0 if com_status < 0 else 1)
    assert ole.CoTaskMemFree.call_count == (1 if result_buffer is not None else 0)
    assert (caught.value.stage, caught.value.code) == ("environment", expected_code)
    assert str(caught.value) == "Falha de transporte SFTP"
    formatted = "".join(traceback.format_exception(caught.value))
    assert all(value not in formatted for value in sensitive)
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize(
    ("error", "stage", "code"),
    [
        (
            subprocess.TimeoutExpired("sftp", 1, stderr="fixture secreta"),
            "timeout",
            None,
        ),
        (OSError(5, "fixture secreta"), "os_error", 5),
    ],
)
def test_sftp_failure_does_not_publish_success(
    tmp_path, monkeypatch, error, stage, code
):
    monkeypatch.setattr(sync, "_require_sftp_custody", lambda: None)
    key = tmp_path / "id_ed25519"
    known = tmp_path / "known_hosts"
    key.touch()
    known.touch()
    transport = sync.SFTPTransport(
        host="vps.example",
        user="ibd",
        port=22,
        key_file=key,
        known_hosts=known,
        remote_directory="/srv/ibd/inbox",
    )
    local = write_snapshot(sample(), tmp_path)
    monkeypatch.setattr(subprocess, "run", MagicMock(side_effect=error))
    with pytest.raises(sync.SFTPTransportError, match="SFTP") as caught:
        transport.send(local, local.name.split(".")[0])
    assert (caught.value.stage, caught.value.code) == (stage, code)
    assert "fixture secreta" not in str(caught.value)


@pytest.mark.parametrize(
    "message", ["Host key verification failed", "Permission denied (publickey)"]
)
def test_sftp_rejects_host_key_or_authentication_failure(
    tmp_path, monkeypatch, message
):
    monkeypatch.setattr(sync, "_require_sftp_custody", lambda: None)
    key = tmp_path / "id_ed25519"
    known = tmp_path / "known_hosts"
    key.touch()
    known.touch()
    transport = sync.SFTPTransport(
        host="vps.example",
        user="ibd",
        port=22,
        key_file=key,
        known_hosts=known,
        remote_directory="/srv/ibd/inbox",
    )
    data = sample()
    local = write_snapshot(data, tmp_path)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: MagicMock(returncode=255, stderr=message),
    )
    with pytest.raises(RuntimeError, match="Falha de transporte SFTP") as caught:
        transport.send(local, data["snapshot_id"])
    assert message not in str(caught.value)
    assert (caught.value.stage, caught.value.code) == ("exit", 255)


def test_invalid_host_or_remote_path_is_rejected(tmp_path):
    key = tmp_path / "key"
    known = tmp_path / "known"
    key.touch()
    known.touch()
    with pytest.raises(ValueError):
        sync.SFTPTransport(
            host="evil;command",
            user="ibd",
            port=22,
            key_file=key,
            known_hosts=known,
            remote_directory="/srv/ibd",
        )
    with pytest.raises(ValueError):
        sync.SFTPTransport(
            host="vps.example",
            user="ibd",
            port=22,
            key_file=key,
            known_hosts=known,
            remote_directory="/srv/../tmp",
        )


def test_sender_lock_failure_status_and_no_personal_log(tmp_path, monkeypatch):
    data = sample()
    monkeypatch.setattr(sync, "extract_snapshot", lambda _, **kwargs: data)
    transport = MagicMock()
    with (
        sync.exclusive_run(tmp_path, "sender"),
        pytest.raises(RuntimeError, match="simultânea"),
    ):
        sync.send_snapshot(object(), transport, tmp_path, approved_companies=(1,))
    transport.send.side_effect = RuntimeError("falha sintética")
    with pytest.raises(RuntimeError):
        sync.send_snapshot(object(), transport, tmp_path, approved_companies=(1,))
    status = json.loads((tmp_path / "sender.status.json").read_text())
    assert status["status"] == "reconciliation_required"
    assert "Pessoa Fictícia" not in json.dumps(status)
    assert not (tmp_path / ".sender.lock").exists()


@custody_platform
def test_receiver_valid_duplicate_partial_old_and_failure(tmp_path, monkeypatch):
    inbox, control = receiver_with_state(tmp_path, monkeypatch)
    out = tmp_path / "out"
    out.mkdir()
    db = tmp_path / "panel.sqlite3"
    first = sample(generated_at=(datetime.now(UTC) - timedelta(days=1)).isoformat())
    publish_attempt(inbox, write_snapshot(first, out))
    (inbox / "incomplete.part").write_text("partial")  # Fora do protocolo: ignorado.
    pending = publish_attempt(inbox, write_snapshot(sample(), out), ready=False)
    assert sync.import_inbox(inbox, db) == 1
    assert sync.import_inbox(inbox, db) == 0
    assert StoredSource(db).companies()[0]["name"] == "Empresa Fictícia"
    second = sample(companies=[{"codi_emp": 1, "nome_emp": "Outra Empresa Fictícia"}])
    publish_attempt(inbox, write_snapshot(second, out))
    assert sync.import_inbox(inbox, db) == 1
    assert load_snapshot(db)["snapshot_id"] == second["snapshot_id"]
    with (
        sync.exclusive_run(control, "receiver"),
        pytest.raises(RuntimeError, match="simultânea"),
    ):
        sync.import_inbox(inbox, db)
    broken = inbox / ("attempt-" + uuid4().hex)
    broken.mkdir(mode=0o700)
    name = f"{uuid4()}.snapshot.json"
    (broken / name).write_text("not json")
    (broken / (name + ".manifest.json")).write_text("{}")
    (broken / "ready").write_text("{}")
    for entry in broken.iterdir():
        entry.chmod(0o600)
    assert sync.import_inbox(inbox, db) == 0
    assert load_snapshot(db)["snapshot_id"] == second["snapshot_id"]
    assert sorted(entry.name for entry in broken.iterdir()) == sorted([name, name + ".manifest.json", "ready"])
    assert (control / "custody" / broken.name / "rejected.json").exists()
    assert pending.exists() and not (control / "custody" / pending.parent.name).exists()
    assert (
        json.loads((control / "receiver.status.json").read_text())["status"] == "rejected"
    )


@custody_platform
def test_sender_to_receiver_fictional_flow(tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    inbox, _ = receiver_with_state(tmp_path, monkeypatch)
    data = sample()
    monkeypatch.setattr(sync, "extract_snapshot", lambda _, **kwargs: data)

    class FakeTransport:
        def send(self, local_file: Path, snapshot_id: str):
            publish_attempt(inbox, local_file)

    sync.send_snapshot(object(), FakeTransport(), out, approved_companies=(1,))
    assert sync.import_inbox(inbox, tmp_path / "panel.sqlite3") == 1
    assert (
        StoredSource(tmp_path / "panel.sqlite3").companies()[0]["name"]
        == "Empresa Fictícia"
    )
