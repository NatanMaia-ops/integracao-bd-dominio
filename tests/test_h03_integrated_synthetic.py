"""Fluxo integrado com SQLite e pessoas exclusivamente sintéticos, sem transporte."""
from copy import deepcopy
from datetime import date, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from integracao_bd_dominio.extractor import extract_snapshot
from integracao_bd_dominio.snapshots import import_snapshot, load_snapshot, validate_snapshot
from integracao_bd_dominio.stored_data import StoredSource
from integracao_bd_dominio.web import create_app
from test_extraction_scope import db  # noqa: F401 - fixture de origem descartável
from test_functional_consistency import client_for, sign_in, pdf_text


def test_extract_import_reports_and_failed_update(db, tmp_path, monkeypatch):
    today = date.today()
    # Os códigos abaixo são apenas fixtures; não homologam a semântica do Domínio.
    for table in ("FOAFASTAMENTOS", "FOFERIAS_AQUISITIVOS", "FOEMPREGADOS_ATESTADOS_OCUPACIONAIS", "foempregados"):
        db.execute(f"DELETE FROM bethadba.{table}")
    db.execute("INSERT INTO bethadba.fofiliais VALUES (1, 8, 'Filial Sintetica')")
    cases = [(1, 7, 1, "TrabalhoTeste", [1]), (1, 7, 2, "AfastadoTeste", [5]),
             (1, 8, 3, "FeriasTeste", [9]), (1, 8, 4, "DesligadoTeste", [8]),
             (1, 7, 5, "DesconhecidoTeste", [999]), (1, 7, 6, "MultiploTeste", [1, 5]),
             (2, 7, 7, "OutraEmpresaTeste", [1])]
    for company, branch, employee, name, codes in cases:
        db.execute("INSERT INTO bethadba.foempregados VALUES (?, ?, ?, ?, 'M', '2025-01-01')", (company, branch, employee, name))
        for code in codes:
            db.execute("INSERT INTO bethadba.FOAFASTAMENTOS VALUES (?, ?, ?, '2025-01-01', NULL)", (company, employee, code))
        deadline = (today + timedelta(days=20)).isoformat()
        db.execute("INSERT INTO bethadba.FOFERIAS_AQUISITIVOS VALUES (?, ?, 1, '2025-01-01', '2025-12-31', ?, 30, 5, 0, 'X')", (company, employee, deadline))
        expiration = None if employee == 3 else (today + timedelta(days=10 if employee == 2 else -1)).isoformat()
        db.execute("INSERT INTO bethadba.FOEMPREGADOS_ATESTADOS_OCUPACIONAIS VALUES (?, ?, 1, '2025-01-01', 'S', ?)", (company, employee, expiration))
    snapshot = extract_snapshot(db, approved_companies=(1, 2), snapshot_version=2, reference_date=today)
    snapshot["generated_at"] = (datetime.fromisoformat(snapshot["generated_at"]) - timedelta(seconds=1)).isoformat()
    states = {row["nome"]: row["situacao_funcional"] for row in snapshot["employees"]}
    assert states == {"TrabalhoTeste": "ativo", "AfastadoTeste": "afastado", "FeriasTeste": "ferias", "DesligadoTeste": "desligado", "DesconhecidoTeste": "desconhecida", "MultiploTeste": "desconhecida", "OutraEmpresaTeste": "ativo"}
    validate_snapshot(snapshot)
    target = tmp_path / "panel.sqlite3"
    assert import_snapshot(target, snapshot)
    db.execute("UPDATE bethadba.FOEMPREGADOS_ATESTADOS_OCUPACIONAIS SET DATA_VENCIMENTO = ? WHERE codi_emp = ? AND I_EMPREGADOS = ?", ((today + timedelta(days=3)).isoformat(), 1, 1))
    updated = extract_snapshot(db, approved_companies=(1, 2), snapshot_version=2, reference_date=today)
    assert import_snapshot(target, updated)
    before = load_snapshot(target)
    assert before["snapshot_id"] == updated["snapshot_id"]
    bad = deepcopy(updated)
    bad["snapshot_id"] = str(uuid4())
    bad["employees"].pop()
    with pytest.raises(ValueError):
        import_snapshot(target, bad)
    assert load_snapshot(target) == before

    client = client_for(monkeypatch, StoredSource(target))
    client.close()
    monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", '{"usuario_sintetico":[1]}')
    client = TestClient(create_app(StoredSource(target)), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    sign_in(client)
    assert client.get("/").status_code == 200
    for path in ("/asos?company=1", "/asos.pdf?company=1"):
        response = client.get(path)
        text = pdf_text(response) if ".pdf" in path else response.text
        for name in ("TrabalhoTeste", "AfastadoTeste", "FeriasTeste"):
            assert name in text
        for name in ("DesligadoTeste", "DesconhecidoTeste", "MultiploTeste", "OutraEmpresaTeste"):
            assert name not in text
    for path in ("/vacations?company=1", "/vacations.pdf?company=1"):
        response = client.get(path)
        text = pdf_text(response) if ".pdf" in path else response.text
        assert "TrabalhoTeste" in text and "OutraEmpresaTeste" not in text
    assert "OutraEmpresaTeste" not in client.get("/asos?company=2").text
    for path in ("/asos?company=1&branch=8", "/asos.pdf?company=1&branch=8"):
        response = client.get(path)
        text = pdf_text(response) if ".pdf" in path else response.text
        assert "FeriasTeste" in text and "TrabalhoTeste" not in text
