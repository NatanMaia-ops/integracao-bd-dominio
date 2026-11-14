import json
import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from integracao_bd_dominio import extractor
from integracao_bd_dominio.snapshots import (
    import_snapshot,
    load_snapshot,
    validate_snapshot,
)
from integracao_bd_dominio.stored_data import StoredSource
from integracao_bd_dominio.web import create_app


@pytest.fixture
def simulated(monkeypatch):
    connection = MagicMock()
    companies = [{"codi_emp": 1, "nome_emp": "Empresa Fictícia"}]
    employees = [
        {
            "codi_emp": 1,
            "i_empregados": 2,
            "i_filiais": 3,
            "funcionario_nome": "Pessoa Sintética",
        }
    ]
    vacations = [
        {
            "codi_emp": 1,
            "i_empregados": 2,
            "i_ferias_aquisitivos": 4,
            "data_inicio": date(2025, 1, 1),
            "data_fim": date(2025, 12, 31),
            "limite_para_gozo": None,
            "situacao": "CÓDIGO_DESCONHECIDO",
            "dias_direito": Decimal(30),
            "dias_gozados": Decimal("12.5"),
            "dias_abono": None,
        }
    ]
    certificates = [
        {
            "codi_emp": 1,
            "i_empregados": 2,
            "i_atestado_ocupacional": 5,
            "data": datetime(2026, 1, 1, tzinfo=UTC),
            "tipo": "X",
            "data_vencimento": None,
        }
    ]
    monkeypatch.setattr(
        extractor, "execute_query_as_dicts", lambda *args, **kwargs: companies
    )
    monkeypatch.setattr(extractor, "list_employees", lambda *args, **kwargs: employees)
    monkeypatch.setattr(
        extractor, "list_vacation_periods", lambda *args, **kwargs: vacations
    )
    monkeypatch.setattr(
        extractor,
        "list_occupational_certificates",
        lambda *args, **kwargs: certificates,
    )
    monkeypatch.setattr(
        extractor,
        "_count",
        lambda _, table: dict(
            zip(
                (
                    "geempre",
                    "foempregados",
                    "FOFERIAS_AQUISITIVOS",
                    "FOEMPREGADOS_ATESTADOS_OCUPACIONAIS",
                ),
                (len(companies), len(employees), len(vacations), len(certificates)),
                strict=True,
            )
        )[table],
    )
    return connection, companies, employees, vacations, certificates


def test_extract_valid_dates_nulls_codes_and_identity(simulated):
    data = extractor.extract_snapshot(simulated[0])
    assert validate_snapshot(data) is data
    assert data["version"] == 1
    assert data["employees"][0]["situacao_funcional"] == "desconhecida"
    assert data["vacations"][0]["situacao"] == "CÓDIGO_DESCONHECIDO"
    assert data["vacations"][0]["dias_gozados"] == 12.5
    assert data["vacations"][0]["limite_para_gozo"] is None
    assert data["certificates"][0]["data"] == "2026-01-01"
    assert data["certificates"][0]["data_vencimento"] is None
    assert (
        len(
            {
                (r["codi_emp"], r["i_empregados"], r["i_ferias_aquisitivos"])
                for r in data["vacations"]
            }
        )
        == 1
    )


def test_extractor_rejects_entity_above_limit(simulated, monkeypatch):
    monkeypatch.setenv("IBD_MAX_EMPLOYEES", "1")
    simulated[2].append({**simulated[2][0], "i_empregados": 3})
    with pytest.raises(ValueError, match="Limite de registros"):
        extractor.extract_snapshot(simulated[0])


def test_employee_classification_requires_validated_adapter(simulated):
    default = extractor.extract_snapshot(simulated[0])
    assert default["employees"][0]["situacao_funcional"] == "desconhecida"
    classified = extractor.extract_snapshot(
        simulated[0], classify_employee=lambda row: "afastado"
    )
    assert classified["employees"][0]["situacao_funcional"] == "afastado"
    with pytest.raises(ValueError, match="Classificação funcional"):
        extractor.extract_snapshot(
            simulated[0], classify_employee=lambda row: "CODIGO_DOMINIO_SEM_MAPA"
        )
    with pytest.raises(RuntimeError, match="adaptador"):
        extractor.extract_snapshot(
            simulated[0],
            classify_employee=lambda row: (_ for _ in ()).throw(
                RuntimeError("adaptador")
            ),
        )


def test_query_failure_or_incomplete_result_never_writes(
    simulated, monkeypatch, tmp_path
):
    connection, _, _, vacations, _ = simulated
    monkeypatch.setattr(
        extractor,
        "list_occupational_certificates",
        MagicMock(side_effect=RuntimeError("erro sintético")),
    )
    with pytest.raises(RuntimeError):
        extractor.extract_snapshot(connection)
    assert list(tmp_path.iterdir()) == []
    monkeypatch.setattr(
        extractor, "list_occupational_certificates", lambda *args, **kwargs: []
    )
    with pytest.raises(ValueError, match="incompleta"):
        extractor.extract_snapshot(connection)
    vacations.append(vacations[0].copy())
    with pytest.raises(ValueError, match="incompleta|duplicada"):
        extractor.extract_snapshot(connection)


def test_empty_query_is_valid_when_all_source_counts_are_zero(simulated):
    _, companies, employees, vacations, certificates = simulated
    for rows in (companies, employees, vacations, certificates):
        rows.clear()
    assert all(
        not extractor.extract_snapshot(simulated[0])[name]
        for name in ("companies", "employees", "vacations", "certificates")
    )


def test_atomic_write_and_no_log_leak(simulated, tmp_path, caplog, monkeypatch):
    data = extractor.extract_snapshot(simulated[0])
    caplog.set_level(logging.DEBUG)
    path = extractor.write_snapshot(data, tmp_path)
    assert json.loads(path.read_text(encoding="utf-8")) == data
    assert "Pessoa Sintética" not in caplog.text
    with pytest.raises(FileExistsError):
        extractor.write_snapshot(data, tmp_path)
    assert not list(tmp_path.glob(".snapshot-*.tmp"))
    with pytest.raises(ValueError):
        extractor.write_snapshot(data, ".")


def test_end_to_end_simulated_queries_to_panel(simulated, tmp_path, monkeypatch):
    data = extractor.extract_snapshot(simulated[0])
    file = extractor.write_snapshot(data, tmp_path)
    db = tmp_path / "panel.sqlite3"
    assert import_snapshot(db, json.loads(file.read_text(encoding="utf-8")))
    source = StoredSource(db)
    assert source.companies()[0]["name"] == "Empresa Fictícia"
    assert source.vacations()[0]["employee"] == "Pessoa Sintética"
    assert source.certificates()[0]["expiration"] is None
    assert load_snapshot(db)["snapshot_id"] == data["snapshot_id"]
    for name, value in {
        "IBD_WEB_USER": "test",
        "IBD_WEB_PASSWORD": "synthetic_secret",
        "IBD_WEB_SESSION_SECRET": "synthetic_session_secret_longer_than_32",
    }.items():
        monkeypatch.setenv(name, value)
    app = create_app(source)
    client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    import re

    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(
        1
    )
    client.post(
        "/login", data={"user": "test", "password": "synthetic_secret", "csrf": token}
    )
    assert "Pessoa Sintética" in client.get("/vacations").text
    assert "Pessoa Sintética" in client.get("/asos").text


def test_reject_old_and_unexpected_empty_replacement(simulated, tmp_path):
    db = tmp_path / "panel.sqlite3"
    current = extractor.extract_snapshot(simulated[0])
    import_snapshot(db, current)
    old = extractor.extract_snapshot(simulated[0])
    old["generated_at"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    with pytest.raises(ValueError, match="antigo"):
        import_snapshot(db, old)
    assert load_snapshot(db)["snapshot_id"] == current["snapshot_id"]
    empty = extractor.extract_snapshot(simulated[0])
    empty["generated_at"] = (
        datetime.fromisoformat(current["generated_at"]) + timedelta(seconds=1)
    ).isoformat()
    for name in ("companies", "employees", "vacations", "certificates"):
        empty[name] = []
    with pytest.raises(ValueError, match="vazio"):
        import_snapshot(db, empty)
    assert load_snapshot(db)["snapshot_id"] == current["snapshot_id"]
    assert import_snapshot(
        db, empty, allow_empty=True, authorization_reason="teste controlado"
    )
    import sqlite3

    with sqlite3.connect(db) as connection:
        reason = connection.execute(
            "SELECT reason FROM import_audit WHERE snapshot_id = ?",
            (empty["snapshot_id"],),
        ).fetchone()[0]
    assert reason == "teste controlado"


def test_reused_id_with_changed_content_is_rejected(simulated, tmp_path):
    db = tmp_path / "panel.sqlite3"
    original = extractor.extract_snapshot(simulated[0])
    import_snapshot(db, original)
    changed = {
        **original,
        "companies": [{"codi_emp": 1, "nome_emp": "Outra Empresa Fictícia"}],
    }
    with pytest.raises(ValueError, match="reutilizado"):
        import_snapshot(db, changed)
    assert load_snapshot(db)["companies"] == original["companies"]
