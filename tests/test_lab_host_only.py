import json
import sys
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from integracao_bd_dominio import sync
from integracao_bd_dominio.extractor import write_snapshot
from integracao_bd_dominio.incidents import initialize_history
from integracao_bd_dominio.snapshots import load_snapshot, validate_snapshot
from scripts import lab_host_only, lab_sender


@pytest.fixture
def lab(tmp_path, monkeypatch):
    for name in ("out", "ssh", "evidence", "inbox", "db"):
        (tmp_path / name).mkdir(mode=0o700)
    for name in ("id_ed25519", "known_hosts"):
        path = tmp_path / "ssh" / name
        path.write_bytes(b"synthetic fixture")
        path.chmod(0o600)
    initialize_history(tmp_path / "inbox")
    monkeypatch.setattr(lab_host_only, "_require_windows", lambda: None)
    binary = tmp_path / "sftp.exe"
    monkeypatch.setattr(lab_sender, "_windows_openssh_client", lambda *_: str(binary))
    return tmp_path


# Aposentadoria formal (R2.3.7): o ensaio Host-Only A→B foi homologado em
# 20/11/2026 e está congelado (docs/laboratorio-host-only.md). Estes fluxos
# publicam na raiz do inbox sem manifesto, protocolo substituído pelas
# tentativas isoladas da R2.3.5. O script congelado não é migrado nem
# reexecutado; a cobertura atual está em test_attempt_delivery e test_sync.
frozen_root_protocol = pytest.mark.skip(
    reason="Laboratório Host-Only congelado: fluxo de publicação na raiz substituído pela R2.3.5"
)


def _send(lab, cycle, **settings):
    options = {"reviewed": True, "windows_acls_reviewed": True, **settings}
    return lab_host_only.send_cycle(lab, cycle, **options)


def _receive(lab, cycle, snapshot_id, **settings):
    return lab_host_only.receive_cycle(
        lab / "inbox", lab / "db", cycle, snapshot_id, reviewed=True, **settings
    )


@frozen_root_protocol
def test_a_idempotence_and_b_use_real_receiver_and_sqlite(lab):
    inbox = lab / "inbox"

    def publish(path, snapshot_id):
        final = inbox / path.name
        partial = final.with_suffix(".json.part")
        partial.write_bytes(path.read_bytes())
        partial.chmod(0o600)
        assert not final.exists()
        partial.replace(final)
        assert path.name == f"{snapshot_id}.snapshot.json"

    transport = Mock(side_effect=publish)
    factory = Mock(return_value=SimpleNamespace(send=transport))
    first = _send(lab, "A", transport_factory=factory)
    result_a = _receive(lab, "A", first["snapshot_id"])
    assert result_a["counts"] == {
        "companies": 1,
        "employees": 1,
        "vacations": 0,
        "certificates": 0,
    }
    assert result_a["employee_ids"] == [10]
    assert result_a["snapshot_id"] == first["snapshot_id"]
    assert (result_a["imported"], result_a["reimported"]) == (1, 0)
    database = lab / "db" / "host-only.sqlite3"
    assert load_snapshot(database)["imported_at"] == result_a["imported_at"]

    second = _send(lab, "B", transport_factory=factory)
    result_b = _receive(
        lab, "B", second["snapshot_id"], previous_id=first["snapshot_id"]
    )
    assert result_b["snapshot_id"] == second["snapshot_id"] != first["snapshot_id"]
    assert result_b["counts"]["companies"] == 1
    assert result_b["counts"]["employees"] == 2
    assert result_b["employee_ids"] == [10, 11]
    assert (result_b["imported"], result_b["reimported"]) == (1, 0)
    assert load_snapshot(database)["imported_at"] == result_b["imported_at"]
    for evidence in (first, second):
        received = inbox / f"{evidence['snapshot_id']}.snapshot.json"
        assert sha256(received.read_bytes()).hexdigest() == evidence["sha256"]
    assert transport.call_count == 2


@frozen_root_protocol
def test_openssh_isolated_fixed_target_and_temp_publication(lab, monkeypatch):
    execute = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(sync.subprocess, "run", execute)
    evidence = _send(lab, "A")
    argv = execute.call_args.args[0]
    assert argv[-1] == "ibd-sftp@192.168.56.20"
    assert argv[argv.index("-P") + 1] == "22"
    assert Path(argv[argv.index("-i") + 1]) == lab / "ssh" / "id_ed25519"
    assert "StrictHostKeyChecking=yes" in argv
    assert "IdentityAgent=none" in argv
    assert argv[argv.index("-F") + 1] == "none"
    final = f"/incoming/{evidence['snapshot_id']}.snapshot.json"
    put, rename = execute.call_args.kwargs["input"].splitlines()
    assert put.endswith(f'"{final}.part"')
    assert rename == f'rename "{final}.part" "{final}"'
    assert lab_sender.LAB_DESTINATIONS == {
        "192.168.253.20": (2222, "ibd-sftp-lab", "/inbox"),
        "127.0.0.1": (2222, "ibd-sftp-lab", "/inbox"),
    }


def test_lab_destinations_remain_explicit():
    assert lab_sender.LAB_DESTINATIONS == {
        "192.168.253.20": (2222, "ibd-sftp-lab", "/inbox"),
        "127.0.0.1": (2222, "ibd-sftp-lab", "/inbox"),
    }


@pytest.mark.parametrize("missing", ["reviewed", "windows_acls_reviewed"])
def test_sender_requires_reviews_before_transport(lab, missing):
    factory = Mock()
    with pytest.raises(ValueError, match="obrigatórios"):
        _send(lab, "A", transport_factory=factory, **{missing: False})
    factory.assert_not_called()


@pytest.mark.parametrize(
    ("stage", "code"), [("exit", 255), ("environment", None), ("environment", 5)]
)
def test_sender_preserves_failure_json_and_reports_safe_detail(
    monkeypatch, capsys, stage, code
):
    error = sync.SFTPTransportError(stage, code)
    error.stderr = "fixture sensível"
    monkeypatch.setattr(lab_host_only, "send_cycle", Mock(side_effect=error))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "lab_host_only",
            "send",
            "--lab-root",
            "fixture",
            "--cycle",
            "A",
            "--reviewed",
            "--windows-acls-reviewed",
            "--ssh-sha256",
            "a" * 64,
            "--sftp-sha256",
            "b" * 64,
        ],
    )
    assert lab_host_only.main() == 1
    output = capsys.readouterr()
    assert json.loads(output.out) == {"event": "failed", "command": "send"}
    assert json.loads(output.err) == {
        "event": "sftp_failure",
        "stage": stage,
        "code": code,
    }
    assert "fixture sensível" not in output.out + output.err


def test_rejects_database_environment_before_transport(lab, monkeypatch):
    monkeypatch.setenv("IBD_DB_PASSWORD", "synthetic-unlogged")
    factory = Mock()
    with pytest.raises(ValueError, match="Variáveis de banco"):
        _send(lab, "A", transport_factory=factory)
    factory.assert_not_called()


def test_ambiguous_send_preserves_attempt_and_blocks_later_cycles(lab):
    transport = Mock(side_effect=RuntimeError("synthetic lost confirmation"))
    factory = Mock(return_value=SimpleNamespace(send=transport))
    with pytest.raises(RuntimeError, match="lost confirmation"):
        _send(lab, "A", transport_factory=factory)
    marker = lab / "evidence" / "host-only-A.attempt.json"
    original = marker.read_bytes()
    with pytest.raises(ValueError, match="já tentado"):
        _send(lab, "A", transport_factory=factory)
    with pytest.raises(ValueError, match="confirmado"):
        _send(lab, "B", transport_factory=factory)
    assert marker.read_bytes() == original
    snapshot = lab / "out" / f"{json.loads(original)['snapshot_id']}.snapshot.json"
    assert snapshot.is_file()
    assert not (lab / "evidence" / "host-only-A.sent.json").exists()
    transport.assert_called_once()


@frozen_root_protocol
def test_receiver_refuses_partial_unexpected_and_altered_payloads(lab):
    inbox = lab / "inbox"
    data = lab_host_only.build_snapshot("A")
    target = write_snapshot(data, inbox)
    partial = target.with_suffix(".json.part")
    target.rename(partial)
    with pytest.raises(ValueError, match="esperadas já publicadas"):
        _receive(lab, "A", data["snapshot_id"])
    partial.rename(target)
    unrelated = write_snapshot(lab_host_only.build_snapshot("A"), inbox)
    with pytest.raises(ValueError, match="somente as cargas"):
        _receive(lab, "A", data["snapshot_id"])
    unrelated.rename(unrelated.with_suffix(".json.part"))
    data["employees"][0]["nome"] = "Registro fora da fixture"
    target.write_text(json.dumps(validate_snapshot(data)), encoding="utf-8")
    with pytest.raises(ValueError, match="fixture"):
        _receive(lab, "A", data["snapshot_id"])
    assert not (lab / "db" / "host-only.sqlite3").exists()


@frozen_root_protocol
def test_receiver_rejects_b_before_importing_a(lab):
    a = lab_host_only.build_snapshot("A")
    b = lab_host_only.build_snapshot("B")
    for data in (a, b):
        write_snapshot(data, lab / "inbox")
    with pytest.raises(ValueError, match="ainda não contém"):
        _receive(lab, "B", b["snapshot_id"], previous_id=a["snapshot_id"])
    assert not (lab / "db" / "host-only.sqlite3").exists()


def test_receiver_does_not_open_preexisting_database_for_a(lab, monkeypatch):
    database = lab / "db" / "host-only.sqlite3"
    database.write_bytes(b"fixture de estado anterior")
    load = Mock()
    monkeypatch.setattr(lab_host_only, "load_snapshot", load)
    snapshot_id = lab_host_only.build_snapshot("A")["snapshot_id"]
    with pytest.raises(ValueError, match="SQLite novo"):
        _receive(lab, "A", snapshot_id)
    load.assert_not_called()
    assert database.read_bytes() == b"fixture de estado anterior"
