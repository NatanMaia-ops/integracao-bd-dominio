"""Recência e falha local com relógio e dados sintéticos."""

import json
import os
import re
import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from test_f2_branch_projection import snapshot

from integracao_bd_dominio.provenance import (
    Freshness,
    SnapshotMetadata,
    SourceKind,
    resolve_metadata,
)
from integracao_bd_dominio.snapshots import (
    import_snapshot,
    load_snapshot,
    record_import_failure,
)

NOW = datetime(2026, 1, 2, tzinfo=UTC)


def metadata(imported, *, generated=None, failure=None):
    return SnapshotMetadata("12345678-1234-4234-8234-123456789abc", 1, generated or imported, imported, failure)


def test_window_and_timezone_are_explicit():
    local = timezone(timedelta(hours=-3))
    within = metadata((NOW - timedelta(hours=48)).astimezone(local))
    assert resolve_metadata(SourceKind.SQLITE, within, None, now=NOW).freshness is Freshness.CURRENT
    late = metadata(NOW - timedelta(hours=48, seconds=1))
    assert resolve_metadata(SourceKind.SQLITE, late, None, now=NOW).freshness is Freshness.STALE
    assert resolve_metadata(SourceKind.SQLITE, late, None, now=NOW, max_age_hours=72).freshness is Freshness.CURRENT
    assert resolve_metadata(SourceKind.SQLITE, None, None, now=NOW).freshness is Freshness.NO_DATA


def test_known_failure_is_not_inferred_from_old_data():
    imported = NOW - timedelta(hours=3)
    known = metadata(imported, failure=NOW - timedelta(hours=1))
    assert resolve_metadata(SourceKind.SQLITE, known, None, now=NOW).freshness is Freshness.FAILED
    assert resolve_metadata(SourceKind.SQLITE, metadata(imported), None, now=NOW).freshness is Freshness.CURRENT
    assert resolve_metadata(SourceKind.SQLITE, metadata(imported, failure=NOW + timedelta(days=1)), None, now=NOW).freshness is Freshness.INCONSISTENT


def test_import_recency_and_generation_are_distinct():
    recent = metadata(NOW - timedelta(hours=1), generated=NOW - timedelta(days=5))
    result = resolve_metadata(SourceKind.SQLITE, recent, None, now=NOW)
    assert result.freshness is Freshness.CURRENT and result.generation_stale
    failed = metadata(NOW - timedelta(hours=49), failure=NOW - timedelta(hours=1))
    assert resolve_metadata(SourceKind.SQLITE, failed, None, now=NOW).freshness is Freshness.FAILED_STALE
    recovered = metadata(NOW - timedelta(hours=1), failure=NOW - timedelta(hours=2))
    assert resolve_metadata(SourceKind.SQLITE, recovered, None, now=NOW).freshness is Freshness.CURRENT
    missing = metadata(None, generated=NOW - timedelta(hours=1))
    assert resolve_metadata(SourceKind.SQLITE, missing, None, now=NOW).freshness is Freshness.UNCONFIRMED
    for invalid in ("garbage", "2026-01-01T00:00:00"):
        with pytest.raises(ValueError):
            SnapshotMetadata.from_snapshot({"snapshot_id": "12345678-1234-4234-8234-123456789abc", "version": 1, "generated_at": NOW.isoformat(), "imported_at": invalid})
    future = metadata(NOW + timedelta(hours=1), generated=NOW)
    assert resolve_metadata(SourceKind.SQLITE, future, None, now=NOW).freshness is Freshness.INCONSISTENT


@pytest.mark.parametrize("version", [1, 2])
def test_local_failure_survives_reopen_and_success_clears_it(tmp_path, version):
    db = tmp_path / "panel.sqlite3"
    first = snapshot()
    first["version"] = version
    assert import_snapshot(db, first)
    before = load_snapshot(db)
    assert record_import_failure(db)
    after = load_snapshot(db)
    assert after["imported_at"] == before["imported_at"]
    assert after["employees"] == before["employees"]
    assert SnapshotMetadata.from_snapshot(after).local_import_failure_at is not None
    newer = snapshot()
    newer["version"] = version
    newer["snapshot_id"] = "22345678-1234-4234-8234-123456789abc"
    newer["generated_at"] = "2025-02-01T00:00:00+00:00"
    assert import_snapshot(db, newer)
    assert load_snapshot(db)["local_import_failure_at"] is None


def test_no_database_is_created_to_record_failure(tmp_path):
    db = tmp_path / "missing.sqlite3"
    assert not record_import_failure(db)
    assert not db.exists()


def test_dashboard_shows_import_delay_and_old_generation(tmp_path, monkeypatch):
    from integracao_bd_dominio.stored_data import StoredSource
    from integracao_bd_dominio.web import create_app
    db = tmp_path / "panel.sqlite3"
    assert import_snapshot(db, snapshot())
    timestamp = (datetime.now(UTC) - timedelta(hours=49)).isoformat()
    with sqlite3.connect(db) as connection:
        connection.execute("UPDATE snapshot_meta SET imported_at=?", (timestamp,))
    for key, value in {"IBD_WEB_ENV": "development", "IBD_WEB_USER": "synthetic", "IBD_WEB_PASSWORD": "synthetic-password", "IBD_WEB_SESSION_SECRET": "synthetic-secret-at-least-32-bytes", "IBD_WEB_COMPANY_AUTHORIZATION": '{"synthetic":[1]}'}.items():
        monkeypatch.setenv(key, value)
    client = TestClient(create_app(StoredSource(db)), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(1)
    assert client.post("/login", data={"user": "synthetic", "password": "synthetic-password", "csrf": token}, follow_redirects=False).status_code == 303
    page = client.get("/").text
    from integracao_bd_dominio.provenance import format_brasilia
    shown = format_brasilia(datetime.fromisoformat(timestamp), label=False)
    assert "Importação local atrasada" in page and shown in page and "horário de Brasília" in page
    assert "Os dados não são atualizados desde" in page  # alerta destacado só em atraso real
    assert "geração do conjunto de dados está fora da janela" in page
    assert "Pessoa" not in page


@pytest.mark.skipif(
    os.name != "nt",
    reason="Custódia POSIX exige modo compartilhado com identidade SFTP separada (root/Docker)",
)
def test_receiver_failure_reappears_in_panel_after_restart(tmp_path, monkeypatch):
    from test_attempt_delivery import attempt

    from integracao_bd_dominio import sync
    from integracao_bd_dominio.incidents import initialize_history
    from integracao_bd_dominio.snapshots import SnapshotRejected
    from integracao_bd_dominio.stored_data import StoredSource
    from integracao_bd_dominio.web import create_app

    db = tmp_path / "panel.sqlite3"
    assert import_snapshot(db, snapshot())
    before = load_snapshot(db)
    inbox, control = tmp_path / "inbox", tmp_path / "control"
    inbox.mkdir(mode=0o700)
    control.mkdir(mode=0o700)
    monkeypatch.setenv("IBD_RECEIVER_STATE_DIR", str(control))
    initialize_history(control)
    incoming = snapshot()
    incoming.update(version=2, snapshot_id="22345678-1234-4234-8234-123456789abc", generated_at="2025-02-01T00:00:00+00:00")
    path = attempt(inbox, incoming)
    # Versão incompatível com o SQLite é falha operacional, não rejeição do snapshot.
    for _ in range(2):
        with pytest.raises(ValueError, match="SQLite separado") as error:
            sync.import_inbox(inbox, db)
        assert not isinstance(error.value, SnapshotRejected)
    custody = control / "custody" / path.parent.name
    assert (custody / "validated.json").exists()
    assert not any((custody / f"{state}.json").exists() for state in sync._TERMINAL_STATES)
    status = json.loads((control / "receiver.status.json").read_text())
    assert status["status"] == "failed"
    after = load_snapshot(db)
    assert after["imported_at"] == before["imported_at"]
    assert after["snapshot_id"] == before["snapshot_id"]
    for name, value in {"IBD_WEB_ENV": "development", "IBD_WEB_USER": "synthetic", "IBD_WEB_PASSWORD": "synthetic-password", "IBD_WEB_SESSION_SECRET": "synthetic-secret-at-least-32-bytes", "IBD_WEB_COMPANY_AUTHORIZATION": '{"synthetic":[1]}'}.items():
        monkeypatch.setenv(name, value)
    with TestClient(create_app(StoredSource(db)), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(1)
        assert client.post("/login", data={"user": "synthetic", "password": "synthetic-password", "csrf": token}, follow_redirects=False).status_code == 303
        for route in ("/", "/vacations?company=1", "/asos?company=1"):
            page = client.get(route).text
            assert "Falha local de importação" in page
            assert before["imported_at"] in page
        pdf = client.get("/asos.pdf?company=1")
        text = " ".join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages)
        assert "Falha local de importação" in text
