"""Composição sintética isolada; não é um comando de extração real."""
import json
from datetime import date
from unittest.mock import Mock

import pytest

from integracao_bd_dominio import extractor, sync
from integracao_bd_dominio.snapshots import import_snapshot, load_snapshot
from integracao_bd_dominio.stored_data import StoredSource
from test_extraction_scope import db  # noqa: F401
from test_functional_consistency import client_for, pdf_text, sign_in


def test_isolated_snapshot_no_transport_and_no_replacement(db, tmp_path, monkeypatch):
    publish = Mock(side_effect=AssertionError("publicação proibida"))
    monkeypatch.setattr(sync, "_publish_and_send", publish)
    data = extractor.extract_snapshot(db, approved_companies=(1,), snapshot_version=1, reference_date=date(2026, 1, 1))
    assert data["version"] == 1
    assert data["employees"][0]["situacao_funcional"] == "desconhecida"
    json_file = extractor.write_snapshot(data, tmp_path)
    assert json.loads(json_file.read_text(encoding="utf-8")) == data
    isolated_db = tmp_path / "homologacao.sqlite3"
    assert import_snapshot(isolated_db, data)
    before = load_snapshot(isolated_db)
    invalid = dict(data, employees=[])
    with pytest.raises(ValueError):
        extractor.write_snapshot(invalid, tmp_path)
    with pytest.raises(ValueError):
        import_snapshot(isolated_db, invalid)
    assert load_snapshot(isolated_db) == before
    client = client_for(monkeypatch, StoredSource(isolated_db))
    sign_in(client)
    for path in ("/asos?company=1", "/asos.pdf?company=1"):
        response = client.get(path)
        text = pdf_text(response) if ".pdf" in path else response.text
        assert "Pessoa" not in text
        assert "Classificação funcional pendente" in text
    publish.assert_not_called()
