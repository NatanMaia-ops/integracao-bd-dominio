"""Emissão versionada e retenção sem serviços externos."""

import json
from copy import deepcopy
from dataclasses import replace
from unittest.mock import Mock

import pytest

from integracao_bd_dominio import extractor, sender, snapshots
from test_extractor import simulated, offline_sender  # fixtures compartilhadas
from test_f2_branch_projection import snapshot


def test_sender_default_v1(offline_sender):
    settings, connector, transport = offline_sender
    path = sender.run_sender(settings, connect_fn=connector, transport=transport)
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == 1
    transport.send.assert_called_once()


def test_sender_explicit_v2_and_receiver(simulated, offline_sender, monkeypatch, tmp_path):
    settings, connector, transport = offline_sender
    rows = simulated[2]
    rows[0].update(current_status_count=1, current_status_code=9)
    monkeypatch.setattr(extractor, "list_employees", Mock(return_value=rows))
    path = sender.run_sender(replace(settings, snapshot_version=2, v2_operation_verified=True), connect_fn=connector, transport=transport)
    data = snapshots.read_snapshot_file(path)
    assert data["version"] == 2
    assert data["employees"][0]["situacao_funcional"] == "ferias"
    db = tmp_path / "v2.sqlite3"
    assert snapshots.import_snapshot(db, data)
    assert snapshots.load_snapshot(db)["employees"][0]["situacao_funcional"] == "ferias"
    transport.send.assert_called_once_with(path, data["snapshot_id"])


@pytest.mark.parametrize("version", [0, 3, "2", True])
def test_invalid_version_fails_before_connect(offline_sender, version):
    settings, connector, transport = offline_sender
    with pytest.raises(ValueError, match="Versão|Uso de v3"):
        sender.run_sender(replace(settings, snapshot_version=version), connect_fn=connector, transport=transport)
    connector.assert_not_called()
    transport.send.assert_not_called()


def test_previous_v1_not_counted_as_v2(offline_sender):
    settings, connector, transport = offline_sender
    sender.run_sender(settings, connect_fn=connector, transport=transport)
    with pytest.raises(ValueError, match="Versão do envio anterior"):
        sender.run_sender(replace(settings, snapshot_version=2, v2_operation_verified=True), connect_fn=connector, transport=transport)
    assert transport.send.call_count == 1


@pytest.mark.parametrize("previously_sent", [True, False])
def test_changed_scope_never_reuses_or_resends_unapproved_snapshot(offline_sender, previously_sent):
    settings, connector, transport = offline_sender
    if previously_sent:
        sender.run_sender(settings, connect_fn=connector, transport=transport)
    else:
        transport.send.side_effect = RuntimeError("synthetic")
        with pytest.raises(RuntimeError):
            sender.run_sender(settings, connect_fn=connector, transport=transport)
        transport.send.side_effect = None
    assert transport.send.call_count == 1
    expected = ValueError if previously_sent else RuntimeError
    message = "escopo aprovado" if previously_sent else "reconciliação"
    with pytest.raises(expected, match=message):
        sender.run_sender(replace(settings, approved_companies=(2,)), connect_fn=connector, transport=transport)
    assert transport.send.call_count == 1


def test_injected_extractor_cannot_bypass_scope(offline_sender):
    settings, connector, transport = offline_sender
    with pytest.raises(ValueError, match="escopo aprovado"):
        sender.run_sender(settings, connect_fn=connector, transport=transport, extract_fn=lambda _: snapshot())
    transport.send.assert_not_called()


@pytest.mark.parametrize("raw", ["", "3", "02", "v2", " 2"])
def test_invalid_version_configuration_fails_closed(monkeypatch, raw):
    monkeypatch.setenv("IBD_EXTRACTION_COMPANIES", "[1]")
    monkeypatch.setenv("IBD_SNAPSHOT_VERSION", raw)
    with pytest.raises(ValueError, match="Versão|Uso operacional de snapshot v3"):
        sender.SenderSettings.from_env()


@pytest.mark.parametrize("failure", ["extract", "transport"])
def test_sender_failure_preserves_receiver_snapshot(offline_sender, tmp_path, failure):
    settings, connector, transport = offline_sender
    db = tmp_path / "receiver.sqlite3"
    assert snapshots.import_snapshot(db, snapshot())
    before = snapshots.load_snapshot(db)
    if failure == "extract":
        extract_fn = Mock(side_effect=RuntimeError("synthetic"))
    else:
        def extract_fn(_):
            data = snapshot()
            for kind in ("companies", "employees", "vacations", "certificates"):
                data[kind] = [row for row in data[kind] if row["codi_emp"] == 1]
            return data
        transport.send.side_effect = RuntimeError("synthetic")
    with pytest.raises(RuntimeError):
        sender.run_sender(settings, connect_fn=connector, transport=transport, extract_fn=extract_fn)
    assert snapshots.load_snapshot(db) == before


def test_failed_import_preserves_snapshot_and_import_time(tmp_path, monkeypatch):
    db = tmp_path / "panel.sqlite3"
    original = snapshot()
    assert snapshots.import_snapshot(db, original)
    before = snapshots.load_snapshot(db)
    newer = deepcopy(original)
    newer["snapshot_id"] = "22345678-1234-4234-8234-123456789abc"
    newer["generated_at"] = "2025-02-01T00:00:00+00:00"
    monkeypatch.setattr(snapshots, "apply_sqlite_permissions", Mock(side_effect=PermissionError("synthetic")))
    with pytest.raises(PermissionError):
        snapshots.import_snapshot(db, newer)
    assert snapshots.load_snapshot(db) == before
