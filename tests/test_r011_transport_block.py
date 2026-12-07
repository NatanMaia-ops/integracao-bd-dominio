"""Falha segura enquanto a custódia SFTP não está comprovada."""
import json
import subprocess
from contextlib import nullcontext
from datetime import UTC, datetime
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from integracao_bd_dominio import sync
from integracao_bd_dominio.extractor import write_snapshot


def snapshot():
    return {"snapshot_id": str(uuid4()), "version": 1,
            "generated_at": datetime.now(UTC).isoformat(),
            "companies": [{"codi_emp": 1, "nome_emp": "sintetica"}],
            "employees": [], "vacations": [], "certificates": []}


def test_transport_blocks_original_post_validation_mutation(tmp_path, monkeypatch):
    value = snapshot()
    path = write_snapshot(value, tmp_path)
    manifest = sync._local_pair(path, value["snapshot_id"], create=True)
    before = (path.read_bytes(), manifest.read_bytes())
    key, known = tmp_path / "key", tmp_path / "known"
    key.touch(); known.touch()
    transport = sync.SFTPTransport(host="example.test", user="test", port=22,
                                   key_file=key, known_hosts=known, remote_directory="/inbox")
    def would_mutate(*args, **kwargs):
        path.write_bytes(b"changed")
        manifest.write_bytes(b"changed")
        return MagicMock(returncode=0)
    process = MagicMock(side_effect=would_mutate)
    monkeypatch.setattr(sync.subprocess, "run", process)
    with pytest.raises(sync.SFTPTransportError) as failure:
        transport.send(path, value["snapshot_id"])
    assert failure.value.stage == "custody_unverified"
    process.assert_not_called()
    assert (path.read_bytes(), manifest.read_bytes()) == before


def test_original_race_reproduced_only_with_guard_and_process_mocked(tmp_path, monkeypatch):
    value = snapshot()
    path = write_snapshot(value, tmp_path)
    manifest = sync._local_pair(path, value["snapshot_id"], create=True)
    expected = path.read_bytes()
    key, known = tmp_path / "key", tmp_path / "known"
    key.touch(); known.touch()
    transport = sync.SFTPTransport(host="example.test", user="test", port=22,
                                   key_file=key, known_hosts=known, remote_directory="/inbox")
    def simulated_process(*args, **kwargs):
        changed = dict(value, companies=[{"codi_emp": 1, "nome_emp": "alterada"}])
        raw = json.dumps(changed).encode()
        altered_manifest = json.dumps(sync._manifest(raw, changed, path.name)).encode()
        path.write_bytes(raw)
        manifest.write_bytes(altered_manifest)
        sync._verify_manifest(altered_manifest, raw, changed, path.name)
        return MagicMock(returncode=0)
    monkeypatch.setattr(sync, "_require_sftp_custody", lambda: None)
    process = MagicMock(side_effect=simulated_process)
    monkeypatch.setattr(sync.subprocess, "run", process)
    transport.send(path, value["snapshot_id"])
    process.assert_called_once()
    assert path.read_bytes() != expected


@pytest.mark.parametrize("failure", [subprocess.TimeoutExpired("synthetic", 1), KeyboardInterrupt()])
def test_uncertain_or_interrupted_send_never_retries(tmp_path, failure):
    value = snapshot()
    transport = MagicMock()
    transport.send.side_effect = failure
    with pytest.raises(type(failure)):
        sync._publish_and_send(value, transport, tmp_path)
    status = json.loads((tmp_path / "sender.status.json").read_text())
    assert status["status"] == "reconciliation_required"
    path = tmp_path / f"{value['snapshot_id']}.snapshot.json"
    assert path.exists() and sync._manifest_path(path).exists()
    connect = MagicMock(return_value=nullcontext(None))
    with pytest.raises(RuntimeError, match="reconciliação"):
        sync.run_daily_sender(connect, transport, tmp_path, extract=lambda _: value)
    connect.assert_not_called()
    assert transport.send.call_count == 1


def test_cannot_send_without_durable_intent(tmp_path, monkeypatch):
    transport = MagicMock()
    def fail(*args, **kwargs):
        raise OSError("synthetic write failure")
    monkeypatch.setattr(sync, "_status", fail)
    with pytest.raises(OSError):
        sync._publish_and_send(snapshot(), transport, tmp_path)
    transport.send.assert_not_called()


def test_legacy_failed_with_snapshot_never_retries(tmp_path):
    value = snapshot()
    sync._status(tmp_path, "sender", "failed", value["snapshot_id"])
    transport, connect = MagicMock(), MagicMock()
    with pytest.raises(RuntimeError, match="reconciliação"):
        sync.run_daily_sender(connect, transport, tmp_path, extract=lambda _: value)
    connect.assert_not_called()
    transport.send.assert_not_called()


def test_previous_day_unconfirmed_publication_blocks_new_round(tmp_path):
    value = snapshot()
    status = {"status": "published_unconfirmed", "snapshot_id": value["snapshot_id"],
              "at": "2020-01-01T00:00:00+00:00"}
    (tmp_path / "sender.status.json").write_text(json.dumps(status), encoding="utf-8")
    transport, connect = MagicMock(), MagicMock()
    with pytest.raises(RuntimeError, match="reconciliação"):
        sync.run_daily_sender(connect, transport, tmp_path, extract=lambda _: value)
    connect.assert_not_called()
    transport.send.assert_not_called()


def test_orphan_snapshot_without_status_blocks_new_round(tmp_path):
    value = snapshot()
    path = write_snapshot(value, tmp_path)
    transport, connect = MagicMock(), MagicMock()
    with pytest.raises(RuntimeError, match="reconciliação"):
        sync.run_daily_sender(connect, transport, tmp_path, extract=lambda _: value)
    connect.assert_not_called()
    transport.send.assert_not_called()
    assert path.exists()


def test_direct_sender_blocks_new_attempt_after_interruption(tmp_path):
    value = snapshot()
    transport = MagicMock()
    transport.send.side_effect = subprocess.TimeoutExpired("synthetic", 1)
    extract = MagicMock(return_value=value)
    with pytest.raises(subprocess.TimeoutExpired):
        sync.send_snapshot(object(), transport, tmp_path, extract=extract, approved_companies=(1,))
    with pytest.raises(RuntimeError, match="reconciliação"):
        sync.send_snapshot(object(), transport, tmp_path, extract=extract, approved_companies=(1,))
    assert extract.call_count == 1
    assert transport.send.call_count == 1


def test_batch_order_is_preserved_in_mock_only(tmp_path, monkeypatch):
    value = snapshot()
    path = write_snapshot(value, tmp_path)
    sync._local_pair(path, value["snapshot_id"], create=True)
    key, known = tmp_path / "key", tmp_path / "known"
    key.touch(); known.touch()
    transport = sync.SFTPTransport(host="example.test", user="test", port=22,
                                   key_file=key, known_hosts=known, remote_directory="/inbox")
    process = MagicMock(return_value=MagicMock(returncode=0))
    monkeypatch.setattr(sync, "_require_sftp_custody", lambda: None)
    monkeypatch.setattr(sync.subprocess, "run", process)
    transport.send(path, value["snapshot_id"])
    lines = process.call_args.kwargs["input"].splitlines()
    assert [line.split()[0] for line in lines] == ["mkdir", "put", "chmod", "put", "chmod", "put", "chmod", "rename"]
    assert lines[3].split('"')[1] == lines[5].split('"')[1]
    assert lines[7].endswith('/ready"')
