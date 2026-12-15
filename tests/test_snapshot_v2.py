"""Férias no contrato versionado, com dados exclusivamente sintéticos."""

from copy import deepcopy
from io import BytesIO
import re

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from integracao_bd_dominio.employee_status import snapshot_status
from integracao_bd_dominio.snapshots import import_snapshot, load_snapshot, validate_snapshot
from integracao_bd_dominio.stored_data import StoredSource
from integracao_bd_dominio.web import create_app
from test_f2_branch_projection import snapshot


def test_extractor_opt_in_v2(monkeypatch):
    from datetime import date
    from unittest.mock import Mock
    from integracao_bd_dominio import extractor
    from test_extractor import simulated

    connection, _, rows, _, _ = simulated.__wrapped__(monkeypatch)
    rows[0].update(current_status_count=1, current_status_code=9)
    monkeypatch.setattr(extractor, "list_employees", Mock(return_value=rows))
    result = extractor.extract_snapshot(connection, reference_date=date(2026, 1, 1), snapshot_version=2, approved_companies=(1,))
    assert result["version"] == 2
    assert result["employees"][0]["situacao_funcional"] == "ferias"


def test_versioned_projection_does_not_reinterpret_v1():
    row = {"current_status_count": 1, "current_status_code": 9}
    assert snapshot_status(row) == "desconhecida"
    assert snapshot_status(row, version=2) == "ferias"
    assert snapshot_status({"current_status_count": 1, "current_status_code": 999}, version=2) == "desconhecida"
    old = snapshot()
    newer = deepcopy(old)
    newer["version"] = 2
    newer["employees"][0]["situacao_funcional"] = "ferias"
    assert validate_snapshot(old) is old
    assert validate_snapshot(newer) is newer
    newer["version"] = 1
    with pytest.raises(ValueError):
        validate_snapshot(newer)
    newer["version"] = 3
    with pytest.raises(ValueError):
        validate_snapshot(newer)
    newer["version"] = 2
    newer["employees"][0]["situacao_funcional"] = "inesperada"
    with pytest.raises(ValueError):
        validate_snapshot(newer)


def test_sqlite_versions_and_old_snapshot_are_preserved(tmp_path):
    old = snapshot()
    newer = deepcopy(old)
    newer["version"] = 2
    newer["employees"][0]["situacao_funcional"] = "ferias"
    old_db = tmp_path / "old.sqlite3"
    new_db = tmp_path / "new.sqlite3"
    assert import_snapshot(old_db, old)
    before = load_snapshot(old_db)
    with pytest.raises(ValueError, match="SQLite separado"):
        import_snapshot(old_db, newer)
    assert load_snapshot(old_db) == before
    assert import_snapshot(new_db, newer)
    loaded = load_snapshot(new_db)
    assert loaded["version"] == 2
    rows = StoredSource(new_db).certificates()
    assert [(r["company_id"], r["branch_id"], r["functional_status"]) for r in rows] == [(1, 7, "ferias"), (2, 8, "desconhecida")]


def test_v2_authorized_html_and_pdf(tmp_path, monkeypatch):
    data = snapshot()
    data["version"] = 2
    data["employees"][0]["situacao_funcional"] = "ferias"
    data["employees"][0]["nome"] = "Pessoa F2 Autorizada"
    data["employees"][1]["situacao_funcional"] = "ferias"
    data["employees"][1]["nome"] = "Pessoa F2 Restrita"
    db = tmp_path / "panel.sqlite3"
    import_snapshot(db, data)
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.setenv("IBD_WEB_USER", "v2-synthetic")
    monkeypatch.setenv("IBD_WEB_PASSWORD", "synthetic-password")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", "synthetic-secret-at-least-32-bytes")
    monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", '{"v2-synthetic":[1]}')
    with TestClient(create_app(StoredSource(db)), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(1)
        assert client.post("/login", data={"user": "v2-synthetic", "password": "synthetic-password", "csrf": token}, follow_redirects=False).status_code == 303
        html = client.get("/asos?company=1").text
        response = client.get("/asos.pdf?company=1")
        pdf = " ".join(page.extract_text() for page in PdfReader(BytesIO(response.content)).pages)
        assert "ferias" in html and "ferias" in pdf
        assert "Pessoa F2 Autorizada" in html and "Pessoa F2 Autorizada" in pdf
        assert "Pessoa F2 Restrita" not in html and "Pessoa F2 Restrita" not in pdf
        denied = client.get("/asos?company=2").text
        denied_pdf = client.get("/asos.pdf?company=2")
        assert "Pessoa F2 Restrita" not in denied
        assert "Pessoa F2 Restrita" not in " ".join(page.extract_text() for page in PdfReader(BytesIO(denied_pdf.content)).pages)
