"""Resiliência da camada de dados com conteúdo exclusivamente sintético."""

import json
import os
import re
import socket
import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from integracao_bd_dominio import sync
from integracao_bd_dominio.incidents import initialize_history
from integracao_bd_dominio.limits import ReportLimitError
from integracao_bd_dominio.pdf_reports import render_report
from integracao_bd_dominio.queries import execute_query_as_dicts
from integracao_bd_dominio.snapshots import (
    import_snapshot,
    load_snapshot,
    read_snapshot_file,
    validate_snapshot,
)
from integracao_bd_dominio.stored_data import StoredSource
from integracao_bd_dominio.web import create_app

# Em POSIX, a custódia exige identidade SFTP separada (modo compartilhado, que depende
# de chown/root); sem ela o receptor recusa a importação por desenho.
custody_platform = pytest.mark.skipif(
    os.name != "nt",
    reason="Custódia POSIX exige modo compartilhado com identidade SFTP separada (root/Docker)",
)


def sample(
    *,
    generated_at=None,
    company_name="Empresa Sintética",
    employee_name="Pessoa Sintética",
):
    return {
        "snapshot_id": str(uuid4()),
        "version": 1,
        "generated_at": generated_at or datetime.now(UTC).isoformat(),
        "companies": [{"codi_emp": 1, "nome_emp": company_name}],
        "employees": [
            {
                "codi_emp": 1,
                "i_empregados": 2,
                "i_filiais": 3,
                "nome": employee_name,
                "situacao_funcional": "desconhecida",
            }
        ],
        "vacations": [
            {
                "codi_emp": 1,
                "i_empregados": 2,
                "i_ferias_aquisitivos": 4,
                "data_inicio": "2025-01-01",
                "data_fim": "2025-12-31",
                "limite_para_gozo": None,
            }
        ],
        "certificates": [],
    }


def web_client(monkeypatch, source=None):
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.setenv("IBD_WEB_USER", "usuario_sintetico")
    monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", '{"usuario_sintetico":[1,2]}')
    monkeypatch.setenv("IBD_WEB_PASSWORD", "senha_sintetica")
    monkeypatch.setenv(
        "IBD_WEB_SESSION_SECRET", "segredo_sintetico_longo_para_testes_123456789"
    )
    return TestClient(
        create_app(source), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)
    )


def sign_in(client):
    page = client.get("/login")
    token = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    response = client.post(
        "/login",
        data={
            "user": "usuario_sintetico",
            "password": "senha_sintetica",
            "csrf": token,
        },
    )
    assert response.status_code == 200


def test_snapshot_file_rejected_before_json_parse(tmp_path, monkeypatch):
    monkeypatch.setenv("IBD_MAX_SNAPSHOT_BYTES", "1024")
    path = tmp_path / "large.snapshot.json"
    path.write_bytes(b"x" * 1025)
    with pytest.raises(ValueError, match="Tamanho"):
        read_snapshot_file(path)


def test_bounded_query_closes_cursor_on_limit():
    cursor = MagicMock()
    cursor.description = [("id",)]
    cursor.fetchmany.return_value = [(1,), (2,)]
    connection = MagicMock()
    connection.cursor.return_value = cursor
    with pytest.raises(ValueError, match="Limite"):
        execute_query_as_dicts(connection, "SELECT id FROM synthetic", max_rows=1)
    cursor.fetchmany.assert_called_once_with(2)
    cursor.fetchall.assert_not_called()
    cursor.close.assert_called_once()


def test_record_text_and_serialized_size_limits(monkeypatch):
    monkeypatch.setenv("IBD_MAX_COMPANIES", "1")
    data = sample()
    data["companies"].append({"codi_emp": 2, "nome_emp": "Empresa B"})
    with pytest.raises(ValueError, match="registros"):
        validate_snapshot(data)
    monkeypatch.setenv("IBD_MAX_TEXT_CHARS", "32")
    with pytest.raises(ValueError, match="Texto"):
        validate_snapshot(sample(company_name="E" * 33))
    monkeypatch.setenv("IBD_MAX_TEXT_CHARS", "512")
    monkeypatch.setenv("IBD_MAX_SNAPSHOT_BYTES", "1024")
    data = sample(company_name="E" * 500, employee_name="P" * 500)
    with pytest.raises(ValueError, match="Tamanho"):
        validate_snapshot(data)


def test_invalid_limit_config_fails_closed(monkeypatch):
    monkeypatch.setenv("IBD_MAX_PDF_ROWS", "not-an-integer")
    with pytest.raises(ValueError, match="Configuração"):
        validate_snapshot(sample())


def test_pdf_limit_refuses_complete_export_without_partial_file(monkeypatch):
    monkeypatch.setenv("IBD_MAX_PDF_ROWS", "1")
    client = web_client(monkeypatch)
    sign_in(client)
    assert client.get("/asos?company=1").status_code == 200
    # A empresa 1 da fonte demo tem dois ASOs elegíveis, acima do limite de 1.
    excessive = client.get("/asos.pdf?company=1")
    assert excessive.status_code == 413
    assert not excessive.content.startswith(b"%PDF-")
    assert (
        client.get("/asos.pdf?company=1&type=Tipo%20fict%C3%ADcio%20X").status_code
        == 200
    )
    with pytest.raises(ReportLimitError):
        render_report(
            "asos",
            [{}, {}],
            generated_at=datetime.now(UTC),
            last_sync=None,
            update_state="Demonstração",
            demo=True,
        )


def attempt_receiver(tmp_path, monkeypatch):
    inbox, control = tmp_path / "inbox", tmp_path / "control"
    inbox.mkdir(mode=0o700)
    control.mkdir(mode=0o700)
    monkeypatch.setenv("IBD_RECEIVER_STATE_DIR", str(control))
    initialize_history(control)
    return inbox, control


def publish_attempt(inbox, data=None, *, content=None):
    """Tentativa R2.3.5: par snapshot/manifesto e marcador publicado por último."""
    name = f"{data['snapshot_id'] if data else uuid4()}.snapshot.json"
    folder = inbox / ("attempt-" + uuid4().hex)
    folder.mkdir(mode=0o700)
    content = json.dumps(data).encode("utf-8") if content is None else content
    manifest = json.dumps(sync._manifest(content, data, name)).encode("ascii") if data else b"{}"
    (folder / name).write_bytes(content)
    (folder / (name + ".manifest.json")).write_bytes(manifest)
    (folder / "ready").write_bytes(manifest)
    for entry in folder.iterdir():
        entry.chmod(0o600)
    return folder / name


@custody_platform
def test_corrupt_older_file_is_quarantined_and_valid_newer_imported(tmp_path, monkeypatch):
    inbox, control = attempt_receiver(tmp_path, monkeypatch)
    db = tmp_path / "panel.sqlite3"
    old = sample(generated_at=(datetime.now(UTC) - timedelta(days=1)).isoformat())
    import_snapshot(db, old)
    bad = publish_attempt(inbox, content=b"{invalid")
    newer = sample(company_name="Empresa Atualizada")
    publish_attempt(inbox, newer)
    assert sync.import_inbox(inbox, db) == 1
    assert load_snapshot(db)["companies"][0]["nome_emp"] == "Empresa Atualizada"
    # A rejeição fica registrada na custódia; a entrada do remetente não é alterada.
    assert bad.read_bytes() == b"{invalid"
    assert (control / "custody" / bad.parent.name / "rejected.json").exists()
    status = json.loads((control / "receiver.status.json").read_text())
    assert status["status"] == "imported_with_rejections"
    assert status["rejected_files"] == 1
    assert "Pessoa" not in json.dumps(status)
    assert "Pessoa" not in (control / "custody" / bad.parent.name / "rejected.json").read_text()
    assert sync.import_inbox(inbox, db) == 0


@custody_platform
def test_excessive_inbox_file_is_quarantined_without_loading(tmp_path, monkeypatch):
    monkeypatch.setenv("IBD_MAX_SNAPSHOT_BYTES", "1024")
    inbox, control = attempt_receiver(tmp_path, monkeypatch)
    path = publish_attempt(inbox, content=b"x" * 1025)
    assert sync.import_inbox(inbox, tmp_path / "panel.sqlite3") == 0
    assert path.exists()
    # Recusado antes da cópia: os bytes excessivos não chegam à custódia.
    custody = control / "custody" / path.parent.name
    assert sorted(entry.name for entry in custody.iterdir()) == ["rejected.json"]


@custody_platform
def test_future_file_cannot_block_a_valid_update(tmp_path, monkeypatch):
    inbox, control = attempt_receiver(tmp_path, monkeypatch)
    db = tmp_path / "panel.sqlite3"
    old = sample(generated_at=(datetime.now(UTC) - timedelta(days=1)).isoformat())
    import_snapshot(db, old)
    future = sample(generated_at=(datetime.now(UTC) + timedelta(days=1)).isoformat())
    future_path = publish_attempt(inbox, future)
    current = sample(company_name="Empresa Atualizada")
    publish_attempt(inbox, current)
    assert sync.import_inbox(inbox, db) == 1
    assert load_snapshot(db)["snapshot_id"] == current["snapshot_id"]
    assert (control / "custody" / future_path.parent.name / "rejected.json").exists()


@custody_platform
def test_quarantine_failure_preserves_previous_snapshot(tmp_path, monkeypatch):
    inbox, control = attempt_receiver(tmp_path, monkeypatch)
    db = tmp_path / "panel.sqlite3"
    old = sample()
    import_snapshot(db, old)
    broken = publish_attempt(inbox, content=b"invalid")
    monkeypatch.setattr(
        sync, "_write_private", lambda *args: (_ for _ in ()).throw(OSError("falha"))
    )
    with pytest.raises(OSError):
        sync.import_inbox(inbox, db)
    assert broken.exists()
    assert load_snapshot(db)["snapshot_id"] == old["snapshot_id"]
    assert (
        json.loads((control / "receiver.status.json").read_text())["status"] == "failed"
    )


def test_active_and_orphan_locks(tmp_path, monkeypatch):
    path = tmp_path / ".receiver.lock"
    path.write_text(
        f"pid=999999 host={socket.gethostname()} started={datetime.now(UTC).isoformat()}\n"
    )
    monkeypatch.setattr(sync, "_process_running", lambda pid: True)
    with (
        pytest.raises(RuntimeError, match="simultânea"),
        sync.exclusive_run(tmp_path, "receiver"),
    ):
        pass
    assert path.exists()
    monkeypatch.setattr(sync, "_process_running", lambda pid: False)
    with sync.exclusive_run(tmp_path, "receiver"):
        assert path.exists()
    assert not path.exists()
    path.write_text("pid=999999 host=outro-host started=2026-01-01T00:00:00+00:00\n")
    with (
        pytest.raises(RuntimeError, match="simultânea"),
        sync.exclusive_run(tmp_path, "receiver"),
    ):
        pass
    assert path.exists()


def test_future_timestamp_timezone_and_clock_warning(tmp_path, monkeypatch):
    monkeypatch.setenv("IBD_MAX_FUTURE_SECONDS", "60")
    now = datetime.now(UTC)
    valid = sample(generated_at=(now + timedelta(seconds=30)).isoformat())
    validate_snapshot(valid)
    equivalent_offset = sample(
        generated_at=now.astimezone(timezone(timedelta(hours=-3))).isoformat()
    )
    validate_snapshot(equivalent_offset)
    naive = sample(generated_at=now.replace(tzinfo=None).isoformat())
    with pytest.raises(ValueError, match="fuso"):
        validate_snapshot(naive)
    future = sample(generated_at=(now + timedelta(seconds=120)).isoformat())
    with pytest.raises(ValueError, match="relógios"):
        import_snapshot(tmp_path / "panel.sqlite3", future)
    assert not (tmp_path / "panel.sqlite3").exists()
    db = tmp_path / "panel.sqlite3"
    current = sample(generated_at=(now - timedelta(days=1)).isoformat())
    import_snapshot(db, current)
    with sqlite3.connect(db) as connection:
        connection.execute(
            "UPDATE snapshot_meta SET generated_at = ?", (future["generated_at"],)
        )
    assert StoredSource(db).update_state() == "Divergência de relógio"
    client = web_client(monkeypatch, StoredSource(db))
    sign_in(client)
    assert "Divergência de relógio" in client.get("/").text
    stale = sample(generated_at=(now - timedelta(hours=1)).isoformat())
    with pytest.raises(ValueError, match="antigo"):
        import_snapshot(db, stale)
    recovered = sample(company_name="Empresa Recuperada")
    assert import_snapshot(db, recovered) is True
    assert load_snapshot(db)["snapshot_id"] == recovered["snapshot_id"]
    with sqlite3.connect(db) as connection:
        reason = connection.execute(
            "SELECT reason FROM import_audit WHERE snapshot_id = ?",
            (recovered["snapshot_id"],),
        ).fetchone()[0]
    assert "timestamp futuro" in reason


def test_inbox_outside_repository_and_private_permissions(tmp_path):
    project = Path(__file__).resolve().parents[1]
    with pytest.raises(ValueError):
        sync.import_inbox(project, tmp_path / "panel.sqlite3")


@pytest.mark.skipif(
    os.name == "nt", reason="ACL do Windows exige validação operacional"
)
def test_inbox_rejects_world_readable_directory(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir(mode=0o755)
    inbox.chmod(0o755)
    with pytest.raises(ValueError, match="permissões"):
        sync.import_inbox(inbox, tmp_path / "panel.sqlite3")


@pytest.mark.skipif(
    os.name == "nt", reason="UID não é exposto pela biblioteca padrão no Windows"
)
def test_inbox_rejects_wrong_owner_uid(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    inbox.mkdir(mode=0o700)
    monkeypatch.setenv("IBD_INBOX_OWNER_UID", str(os.getuid() + 1))
    with pytest.raises(ValueError, match="Proprietário"):
        sync.import_inbox(inbox, tmp_path / "panel.sqlite3")


def test_request_uses_one_snapshot_version(tmp_path, monkeypatch):
    db = tmp_path / "panel.sqlite3"
    first = sample(generated_at=(datetime.now(UTC) - timedelta(days=1)).isoformat())
    import_snapshot(db, first)
    client = web_client(monkeypatch, StoredSource(db))
    sign_in(client)
    old_sync = load_snapshot(db)["imported_at"]
    newer = sample(employee_name="Pessoa Atualizada")
    original = StoredSource.for_request
    changed = [False]

    def swap_after_pin(self):
        pinned = original(self)
        if not changed[0]:
            changed[0] = True
            import_snapshot(db, newer)
        return pinned

    monkeypatch.setattr(StoredSource, "for_request", swap_after_pin)
    first_page = client.get("/vacations")
    assert "Pessoa Sintética" in first_page.text
    assert "Pessoa Atualizada" not in first_page.text
    assert old_sync in first_page.text
    second_page = client.get("/vacations")
    assert "Pessoa Atualizada" in second_page.text
    assert "Pessoa Sintética" not in second_page.text
