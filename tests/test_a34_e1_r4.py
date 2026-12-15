import base64
import hashlib
import hmac
import json
from contextlib import nullcontext
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from integracao_bd_dominio import sync
from scripts import a34_e1_r4 as candidate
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
        "user": "ibd-sftp",
        "remote_directory": "/a34-p1-20261122-7e2f41c9",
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
