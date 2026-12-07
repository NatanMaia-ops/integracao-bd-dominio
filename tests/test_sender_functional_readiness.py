"""Classificação e limitações operacionais usando apenas dados sintéticos."""

import json
import re
from dataclasses import replace
from datetime import date
from io import BytesIO
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from integracao_bd_dominio import extractor, sender, snapshots
from integracao_bd_dominio.stored_data import StoredSource
from integracao_bd_dominio.web import create_app
from test_extractor import simulated, offline_sender
from test_f2_branch_projection import snapshot


@pytest.mark.parametrize("version,code,expected", [
    (1, 1, "ativo"), (1, 5, "afastado"), (1, 9, "desconhecida"),
    (1, 8, "desligado"), (1, 999, "desconhecida"),
    (2, 1, "ativo"), (2, 5, "afastado"), (2, 9, "ferias"),
    (2, 8, "desligado"), (2, 999, "desconhecida"),
])
def test_sender_uses_reference_date_and_preserves_version(simulated, offline_sender, monkeypatch, version, code, expected):
    settings, connector, transport = offline_sender
    rows = simulated[2]
    rows[0].update(current_status_count=1, current_status_code=code)
    query = Mock(return_value=rows)
    monkeypatch.setattr(extractor, "list_employees", query)
    reference = date(2026, 1, 15)
    path = sender.run_sender(replace(settings, snapshot_version=version, v2_operation_verified=(version == 2)), connect_fn=connector, transport=transport, reference_date=reference)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["version"] == version
    assert data["employees"][0]["situacao_funcional"] == expected
    assert query.call_args.kwargs["reference_date"] == reference
    assert query.call_args.kwargs["codi_emp"] == 1


@pytest.mark.parametrize("version", [1, 2])
def test_integral_aso_mode_is_blocked_before_connection(offline_sender, monkeypatch, version):
    settings, connector, transport = offline_sender
    monkeypatch.setenv("IBD_ASO_FULL_OPERATIONAL", "yes")
    with pytest.raises(ValueError, match="não homologada"):
        sender.run_sender(replace(settings, snapshot_version=version), connect_fn=connector, transport=transport)
    connector.assert_not_called()
    transport.send.assert_not_called()


def test_v1_warning_is_visible_even_without_unknown_employees(tmp_path, monkeypatch):
    data = snapshot()
    data["employees"][0]["situacao_funcional"] = "ativo"
    db = tmp_path / "panel.sqlite3"
    snapshots.import_snapshot(db, data)
    for name, value in {"IBD_WEB_ENV": "development", "IBD_WEB_USER": "synthetic", "IBD_WEB_PASSWORD": "synthetic-password", "IBD_WEB_SESSION_SECRET": "synthetic-secret-at-least-32-bytes", "IBD_WEB_COMPANY_AUTHORIZATION": '{"synthetic":[1]}'}.items():
        monkeypatch.setenv(name, value)
    with TestClient(create_app(StoredSource(db)), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(1)
        assert client.post("/login", data={"user": "synthetic", "password": "synthetic-password", "csrf": token}, follow_redirects=False).status_code == 303
        html = client.get("/asos?company=1").text
        pdf = client.get("/asos.pdf?company=1")
        pdf_text = " ".join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages)
        assert "Snapshot v1 não distingue férias" in html
        assert "Snapshot v1 não distingue férias" in " ".join(pdf_text.split())
        assert "Classificação funcional pendente" not in html


def test_v1_pending_is_not_reinterpreted_as_v2(offline_sender):
    settings, connector, transport = offline_sender
    transport.send.side_effect = RuntimeError("synthetic")
    with pytest.raises(RuntimeError):
        sender.run_sender(settings, connect_fn=connector, transport=transport)
    transport.send.side_effect = None
    with pytest.raises(RuntimeError, match="reconciliação"):
        sender.run_sender(replace(settings, snapshot_version=2, v2_operation_verified=True), connect_fn=connector, transport=transport)
    assert transport.send.call_count == 1


def test_web_rejects_attempt_to_enable_unhomologated_aso(monkeypatch):
    monkeypatch.setenv("IBD_ASO_FULL_OPERATIONAL", "yes")
    with pytest.raises(ValueError, match="não homologada"):
        create_app()


def test_v2_requires_explicit_operational_attestation(offline_sender):
    settings, connector, transport = offline_sender
    with pytest.raises(ValueError, match="v2 não verificado"):
        sender.run_sender(replace(settings, snapshot_version=2), connect_fn=connector, transport=transport)
    connector.assert_not_called()
    transport.send.assert_not_called()
