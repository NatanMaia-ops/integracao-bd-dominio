"""Offline regressions for the temporary fail-closed laboratory guards."""
import base64
import hashlib
import importlib.util
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("probe_e01446", ROOT / "scripts/e01443_custody_sftp_probe.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def test_mutation_guard_never_touches_existing_inputs(monkeypatch):
    original = Mock()
    alternate = Mock()
    replace = Mock(side_effect=AssertionError("replacement attempted"))
    monkeypatch.setattr(probe.os, "replace", replace)
    with pytest.raises(RuntimeError, match="NO_GO"):
        probe.mutations_denied((original,), alternate)
    original.assert_not_called()
    assert not original.mock_calls
    replace.assert_not_called()


def test_probe_fails_before_read_or_subprocess(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["probe", "--snapshot", "x", "--manifest", "m",
        "--key", "k", "--known-hosts", "h", "--host-fingerprint", "x",
        "--evidence-parent", "e", "--allow-synthetic-transfer"])
    read = Mock(side_effect=AssertionError("input read"))
    process = Mock(side_effect=AssertionError("process started"))
    monkeypatch.setattr(Path, "read_bytes", read)
    monkeypatch.setattr(subprocess, "Popen", process)
    with pytest.raises(RuntimeError, match="NO_GO"):
        probe.main()
    read.assert_not_called()
    process.assert_not_called()


def test_host_fingerprint_detects_altered_key():
    def entry(blob):
        return b"[127.0.0.1]:2223 ssh-ed25519 " + base64.b64encode(blob) + b"\n"
    blob = b"synthetic-key"
    expected = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    assert probe.fingerprint_known_hosts(entry(blob)) == expected
    assert probe.fingerprint_known_hosts(entry(blob + b"x")) != expected


@pytest.mark.parametrize("data", [b"", b"[127.0.0.1]:2222 ssh-ed25519 YQ==\n",
                                 b"[127.0.0.1]:2223 ssh-ed25519 !!!\n"])
def test_host_key_invalid_data_rejected(data):
    with pytest.raises(ValueError):
        probe.fingerprint_known_hosts(data)


def test_powershell_guards_precede_mutable_operations():
    provision = (ROOT / "scripts/e01444-provision-sftp-lab.ps1").read_text(encoding="utf-8")
    stop = (ROOT / "scripts/e01444-stop-sftp-lab.ps1").read_text(encoding="utf-8")
    assert provision.index("throw 'NO_GO:VolumeExclusivityAndEvidenceCustodyUnproven'") < provision.index("& $docker")
    assert stop.index("throw 'NO_GO:ManifestCustodyUnprovenManualReconciliationRequired'") < stop.index("Get-Content -LiteralPath $ManifestPath")
