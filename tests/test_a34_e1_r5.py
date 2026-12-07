import base64
import hashlib
import hmac
import json
import os
import re
from contextlib import nullcontext
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from integracao_bd_dominio import sync
from integracao_bd_dominio.extractor import write_snapshot
from scripts import a34_e1_r5 as candidate
from scripts import lab_sender


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(
        "socket.socket", Mock(side_effect=AssertionError("network forbidden"))
    )
    monkeypatch.setattr(
        "subprocess.run", Mock(side_effect=AssertionError("subprocess forbidden"))
    )


@pytest.fixture
def execution(tmp_path, monkeypatch):
    root = tmp_path / "a34"
    for name in ("out", "ssh", "evidence"):
        (root / name).mkdir(parents=True)
    # Only placeholder bytes, never a usable private key.
    for name in ("id_ed25519", "known_hosts"):
        (root / "ssh" / name).write_bytes(b"synthetic placeholder")
    historical = tmp_path / "state-d39-a" / "ssh"
    historical.mkdir(parents=True)
    (historical / "id_ed25519").write_bytes(b"historical placeholder")
    checked = []

    def check(path, **kwargs):
        checked.append(path)
        if not path.is_file():
            raise ValueError("missing SSH file")

    monkeypatch.setattr(candidate, "os", SimpleNamespace(name="nt", environ={}))
    monkeypatch.setattr(
        candidate,
        "sys",
        SimpleNamespace(
            flags=SimpleNamespace(isolated=1, no_site=1),
            dont_write_bytecode=True,
            executable=str(tmp_path / "python.exe"),
            path=[],
            stdin=SimpleNamespace(isatty=lambda: True),
        ),
    )
    monkeypatch.setattr(candidate, "RUNTIME", tmp_path / "python.exe")
    monkeypatch.setattr(candidate, "INSTALL", Path(candidate.__file__).absolute())
    monkeypatch.setattr(candidate, "STATE", root)
    monkeypatch.setattr(
        candidate.argparse.ArgumentParser,
        "parse_args",
        lambda self: SimpleNamespace(
            ssh_sha256="a" * 64,
            sftp_sha256="b" * 64,
            reviewed=True,
        ),
    )
    monkeypatch.setattr(candidate, "runner_sid", lambda lab: "runner")
    monkeypatch.setattr(candidate, "check_acls", Mock())
    monkeypatch.setattr(candidate, "verify_pin", Mock())
    monkeypatch.setattr(
        candidate, "check_inbox", lambda: (date.today(), "token", float("inf"))
    )
    monkeypatch.setattr(
        candidate, "check_received", lambda record: ("PASS", "synthetic verification")
    )
    monkeypatch.setattr(lab_sender, "_require_windows_acl", Mock())
    monkeypatch.setattr(lab_sender, "_lab_paths", lambda path: root)
    monkeypatch.setattr(lab_sender, "_check_entry", check)
    monkeypatch.setattr(
        lab_sender, "_windows_openssh_client", lambda *args: "approved-sftp.exe"
    )
    monkeypatch.setattr(lab_sender, "_protect_upload", lambda path: nullcontext())
    sent = Mock()
    transport = Mock(send=sent)
    factory = Mock(return_value=transport)
    monkeypatch.setattr(sync, "SFTPTransport", factory)
    return root, factory, sent, checked


def test_new_identity_and_attempt_before_single_send(execution):
    root, factory, sent, checked = execution

    def inspect(path, snapshot_id):
        record = json.loads((root / "evidence" / "attempt.json").read_bytes())
        assert record["snapshot_id"] == snapshot_id
        assert record["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert record["status"] == "PENDING_RECONCILIATION"

    sent.side_effect = inspect
    assert candidate.main() == 0
    assert factory.call_args.kwargs == {
        "host": "192.168.56.20",
        "port": 22,
        "user": "ibd-a34-e1",
        "remote_directory": "/incoming",
        "key_file": root / "ssh" / "id_ed25519",
        "known_hosts": root / "ssh" / "known_hosts",
        "executable": "approved-sftp.exe",
        "isolated_ssh": True,
    }
    assert root / "ssh" / "id_ed25519" in checked
    sent.assert_called_once()
    with pytest.raises(candidate.Stop):
        candidate.main()
    sent.assert_called_once()


@pytest.mark.parametrize("name", ["id_ed25519", "known_hosts"])
def test_missing_new_identity_never_uses_history(execution, name):
    root, factory, sent, _ = execution
    (root / "ssh" / name).unlink()
    with pytest.raises(ValueError):
        candidate.main()
    factory.assert_not_called()
    sent.assert_not_called()


def test_acl_failure_stops_before_transport(execution, monkeypatch):
    _, factory, sent, _ = execution
    monkeypatch.setattr(
        candidate, "check_acls", Mock(side_effect=candidate.Stop("ACL"))
    )
    with pytest.raises(candidate.Stop):
        candidate.main()
    factory.assert_not_called()
    sent.assert_not_called()


def test_attempt_publication_failure_prevents_send(execution, monkeypatch):
    _, _, sent, _ = execution
    monkeypatch.setattr(
        lab_sender, "_publish_evidence", Mock(side_effect=OSError("synthetic"))
    )
    with pytest.raises(OSError):
        candidate.main()
    sent.assert_not_called()


@pytest.mark.parametrize(
    "failure", [sync.SFTPTransportError("timeout"), KeyboardInterrupt()]
)
def test_ambiguous_send_blocks_next_attempt(execution, failure):
    root, _, sent, _ = execution
    sent.side_effect = failure
    with pytest.raises(candidate.Pending):
        candidate.main()
    assert (
        json.loads((root / "evidence" / "transport.json").read_bytes())["status"]
        == "PENDING_RECONCILIATION"
    )
    with pytest.raises(candidate.Stop):
        candidate.main()
    sent.assert_called_once()


@pytest.mark.parametrize(
    "form",
    ["literal", "hashed", "wrong-host", "wrong-pin", "revoked", "invalid", "multiple"],
)
def test_pin_with_fictional_public_key(tmp_path, monkeypatch, form):
    blob = b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + bytes(range(32))
    pin = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip(
        "="
    )
    monkeypatch.setattr(candidate, "FINGERPRINT", pin)
    host = candidate.HOST
    if form == "hashed":
        salt = bytes(range(20))
        host = (
            "|1|"
            + base64.b64encode(salt).decode()
            + "|"
            + base64.b64encode(hmac.digest(salt, host.encode(), "sha1")).decode()
        )
    if form == "wrong-host":
        host = "192.0.2.1"
    line = host + " ssh-ed25519 " + base64.b64encode(blob).decode()
    if form == "revoked":
        line = "@revoked " + line
    if form == "invalid":
        line = "malformed"
    if form == "multiple":
        line += "\n" + line
    if form == "wrong-pin":
        monkeypatch.setattr(candidate, "FINGERPRINT", "SHA256:incorrect")
    path = tmp_path / "known_hosts"
    path.write_text(line)
    lab = SimpleNamespace(_read_private=lambda path, limit: path.read_bytes())
    if form in {"literal", "hashed"}:
        candidate.verify_pin(path, lab)
    else:
        with pytest.raises(candidate.Stop):
            candidate.verify_pin(path, lab)


@pytest.mark.parametrize("kind", ["directory", "hardlink"])
def test_real_entry_guard_rejects_nonregular_and_hardlinked(tmp_path, kind):
    path = tmp_path / "entry"
    if kind == "directory":
        path.mkdir()
    else:
        path.write_bytes(b"placeholder")
        (tmp_path / "alias").hardlink_to(path)
    with pytest.raises(ValueError):
        lab_sender._check_entry(path)


def test_real_acl_guard_rejects_untrusted_writer(tmp_path):
    lab = SimpleNamespace(
        _WINDOWS_SERVICING_SIDS={"system"},
        _MUTATING_ACCESS=0x530D0156,
        _windows_local_path=lambda path: path,
        _windows_acl=lambda path: ("system", [("untrusted", 0x10000)]),
    )
    with pytest.raises(candidate.Stop):
        candidate.check_acls(lab, [tmp_path / "ssh"], "runner")


def test_reparse_guard_rejects_link_before_reading(tmp_path, monkeypatch):
    monkeypatch.setattr(lab_sender, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(lab_sender, "_windows_attributes", lambda path: 0x400)
    with pytest.raises(ValueError, match="redirecionada"):
        lab_sender._check_entry(tmp_path / "unopened-link")


def test_failed_result_evidence_preserves_attempt_and_blocks_retry(
    execution, monkeypatch
):
    root, _, sent, _ = execution
    publish = lab_sender._publish_evidence

    def fail_result(target, record):
        if target.name == "transport.json":
            raise OSError("synthetic result failure")
        publish(target, record)

    monkeypatch.setattr(lab_sender, "_publish_evidence", fail_result)
    with pytest.raises(candidate.Pending):
        candidate.main()
    assert (root / "evidence" / "attempt.json").is_file()
    with pytest.raises(candidate.Stop):
        candidate.main()
    sent.assert_called_once()


def test_inbox_console_contract(monkeypatch, capsys):
    monkeypatch.setattr(candidate.secrets, "token_hex", lambda size: "challenge")
    monkeypatch.setattr(
        "builtins.input", lambda prompt: f"READY challenge {date.today()}"
    )
    reference, token, _ = candidate.check_inbox()
    assert reference == date.today() and token == "challenge"
    command = capsys.readouterr().out
    assert candidate.INBOX == "/srv/ibd-a34-e1/incoming"
    assert candidate.INBOX in command
    assert "directory:labadmin:ibd-a34-e1:3770" in command
    assert "test ! -L" in command and 'test -z "$marks"' in command
    assert "ibd-sftp" not in command


@pytest.mark.parametrize("reply", ["", "READY old 2026-01-01", "REMOTE challenge"])
def test_inbox_bad_confirmation_blocks_send(execution, monkeypatch, reply):
    _, _, sent, _ = execution
    monkeypatch.setattr(candidate, "check_inbox", check_inbox_original)
    monkeypatch.setattr("builtins.input", lambda prompt: reply)
    with pytest.raises(candidate.Stop):
        candidate.main()
    sent.assert_not_called()


check_inbox_original = candidate.check_inbox


@pytest.mark.parametrize(
    "variant",
    [
        "valid",
        "old-owner",
        "old-group",
        "wrong-mode",
        "wrong-uuid",
        "wrong-hash",
        "incomplete",
        "old-path",
    ],
)
def test_remote_proof_requires_new_identity(monkeypatch, capsys, variant):
    record = {"snapshot_id": "11111111-2222-4333-8444-555555555555", "sha256": "a" * 64}
    fields = [
        "REMOTE",
        "challenge",
        record["snapshot_id"],
        record["sha256"],
        "ibd-a34-e1",
        "ibd-a34-e1",
        "0640",
    ]
    changes = {
        "old-owner": (4, "ibd-sftp"),
        "old-group": (5, "ibd-sftp"),
        "wrong-mode": (6, "0600"),
        "wrong-uuid": (2, "other"),
        "wrong-hash": (3, "b" * 64),
        "old-path": (2, "/srv/ibd-sftp/incoming/file"),
    }
    if variant in changes:
        index, value = changes[variant]
        fields[index] = value
    if variant == "incomplete":
        fields.pop()
    monkeypatch.setattr(candidate.secrets, "token_hex", lambda size: "challenge")
    monkeypatch.setattr("builtins.input", lambda prompt: " ".join(fields))
    verdict, _ = candidate.check_received(record)
    assert verdict == ("PASS" if variant == "valid" else "FAIL")
    command = capsys.readouterr().out
    assert "/srv/ibd-a34-e1/incoming/" in command
    assert "regular file:ibd-a34-e1:ibd-a34-e1:640:1" in command
    assert 'test "$marks" = .' in command
    assert "ibd-sftp" not in command


def test_real_transport_builds_isolated_new_chroot_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "_require_sftp_custody", lambda: None)  # subprocesso simulado
    key, known = tmp_path / "id_ed25519", tmp_path / "known_hosts"
    key.write_bytes(b"unusable synthetic placeholder")
    known.write_bytes(b"synthetic public placeholder")
    identifier = "11111111-2222-4333-8444-555555555555"
    # Desde a R2.3.2 o envio exige par snapshot/manifesto local válido.
    snapshot = write_snapshot(
        {"snapshot_id": identifier, "version": 1,
         "generated_at": "2026-01-01T00:00:00+00:00",
         "companies": [{"codi_emp": 1, "nome_emp": "Empresa ficticia"}],
         "employees": [], "vacations": [], "certificates": []},
        tmp_path,
    )
    sync._local_pair(snapshot, identifier, create=True)
    run = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(sync.subprocess, "run", run)
    monkeypatch.setattr(sync, "_windows_program_data", lambda: r"C:\ProgramData")
    # Caminho absoluto da plataforma; o transporte recusa executável relativo.
    executable = Path(r"C:\Windows\System32\OpenSSH\sftp.exe" if os.name == "nt" else "/usr/bin/sftp")
    transport = sync.SFTPTransport(
        host=candidate.HOST,
        user=candidate.USER,
        port=candidate.PORT,
        remote_directory=candidate.REMOTE,
        key_file=key,
        known_hosts=known,
        executable=str(executable),
        isolated_ssh=True,
    )
    transport.send(snapshot, identifier)
    run.assert_called_once()
    argv = run.call_args.args[0]
    options = run.call_args.kwargs
    assert argv[-1] == "ibd-a34-e1@192.168.56.20"
    for option in (
        "BatchMode=yes",
        "IdentitiesOnly=yes",
        "StrictHostKeyChecking=yes",
        "IdentityAgent=none",
        "GlobalKnownHostsFile=none",
        "PreferredAuthentications=publickey",
    ):
        assert option in argv
    assert argv[argv.index("-F") + 1] == "none"
    assert options["shell"] is False and options["timeout"] == 300
    # Protocolo R2.3.5: tentativa isolada, relativa ao chroot do candidato.
    lines = options["input"].splitlines()
    assert len(lines) == 8
    attempt = lines[0][len('mkdir "'):-1]
    assert re.fullmatch(r"/incoming/attempt-[0-9a-f]{32}", attempt)
    assert lines[1].endswith(f'"{attempt}/{identifier}.snapshot.json"')
    assert lines[3].endswith(f'"{attempt}/{identifier}.snapshot.json.manifest.json"')
    assert lines[5].endswith(f'"{attempt}/ready.part"')
    assert lines[7] == f'rename "{attempt}/ready.part" "{attempt}/ready"'
    assert all(attempt in line for line in lines)
    assert "/srv/" not in options["input"]
