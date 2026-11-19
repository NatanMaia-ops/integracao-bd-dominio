import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from integracao_bd_dominio import sync
from integracao_bd_dominio.extractor import write_snapshot
from integracao_bd_dominio.incidents import initialize_history
from integracao_bd_dominio.snapshots import load_snapshot
from integracao_bd_dominio.stored_data import StoredSource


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


def test_sftp_requires_host_key_key_and_atomic_rename(tmp_path, monkeypatch):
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
    assert kwargs["input"].splitlines()[0].startswith("put ")
    assert kwargs["input"].splitlines()[1].startswith("rename ")
    assert ".part" in kwargs["input"]
    assert kwargs["capture_output"] is True


@pytest.mark.parametrize(
    "error", [subprocess.TimeoutExpired("sftp", 1), OSError("auth failure")]
)
def test_sftp_failure_does_not_publish_success(tmp_path, monkeypatch, error):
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
    with pytest.raises(RuntimeError, match="SFTP"):
        transport.send(local, local.name.split(".")[0])


@pytest.mark.parametrize(
    "message", ["Host key verification failed", "Permission denied (publickey)"]
)
def test_sftp_rejects_host_key_or_authentication_failure(
    tmp_path, monkeypatch, message
):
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
    monkeypatch.setattr(sync, "extract_snapshot", lambda _: data)
    transport = MagicMock()
    with (
        sync.exclusive_run(tmp_path, "sender"),
        pytest.raises(RuntimeError, match="simultânea"),
    ):
        sync.send_snapshot(object(), transport, tmp_path)
    transport.send.side_effect = RuntimeError("falha sintética")
    with pytest.raises(RuntimeError):
        sync.send_snapshot(object(), transport, tmp_path)
    status = json.loads((tmp_path / "sender.status.json").read_text())
    assert status["status"] == "failed"
    assert "Pessoa Fictícia" not in json.dumps(status)
    assert not (tmp_path / ".sender.lock").exists()


def test_receiver_valid_duplicate_partial_old_and_failure(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir(mode=0o700)
    initialize_history(inbox)
    db = tmp_path / "panel.sqlite3"
    first = sample(generated_at=(datetime.now(UTC) - timedelta(days=1)).isoformat())
    write_snapshot(first, inbox)
    (inbox / "incomplete.part").write_text("partial")
    assert sync.import_inbox(inbox, db) == 1
    assert sync.import_inbox(inbox, db) == 0
    assert StoredSource(db).companies()[0]["name"] == "Empresa Fictícia"
    second = sample(companies=[{"codi_emp": 1, "nome_emp": "Outra Empresa Fictícia"}])
    write_snapshot(second, inbox)
    assert sync.import_inbox(inbox, db) == 1
    assert load_snapshot(db)["snapshot_id"] == second["snapshot_id"]
    with (
        sync.exclusive_run(inbox, "receiver"),
        pytest.raises(RuntimeError, match="simultânea"),
    ):
        sync.import_inbox(inbox, db)
    broken = inbox / f"{uuid4()}.snapshot.json"
    broken.write_text("not json")
    broken.chmod(0o600)
    assert sync.import_inbox(inbox, db) == 0
    assert load_snapshot(db)["snapshot_id"] == second["snapshot_id"]
    assert not broken.exists()
    assert len(list((inbox / ".quarantine").glob("*.invalid"))) == 1
    assert (
        json.loads((inbox / "receiver.status.json").read_text())["status"] == "rejected"
    )


def test_sender_to_receiver_fictional_flow(tmp_path, monkeypatch):
    out = tmp_path / "out"
    inbox = tmp_path / "inbox"
    out.mkdir()
    inbox.mkdir(mode=0o700)
    initialize_history(inbox)
    data = sample()
    monkeypatch.setattr(sync, "extract_snapshot", lambda _: data)

    class FakeTransport:
        def send(self, local_file: Path, snapshot_id: str):
            (inbox / f"{snapshot_id}.snapshot.json.part").write_bytes(
                local_file.read_bytes()
            )
            (inbox / f"{snapshot_id}.snapshot.json.part").chmod(0o600)
            (inbox / f"{snapshot_id}.snapshot.json.part").replace(
                inbox / f"{snapshot_id}.snapshot.json"
            )

    sync.send_snapshot(object(), FakeTransport(), out)
    assert sync.import_inbox(inbox, tmp_path / "panel.sqlite3") == 1
    assert (
        StoredSource(tmp_path / "panel.sqlite3").companies()[0]["name"]
        == "Empresa Fictícia"
    )
