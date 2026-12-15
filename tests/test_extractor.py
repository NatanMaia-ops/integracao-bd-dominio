import json
import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from integracao_bd_dominio import extractor, sender, sync
from integracao_bd_dominio.config import DatabaseConfig, RemoteDatabaseConfig
from integracao_bd_dominio.database import open_connection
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
        lambda _, table, company: dict(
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


@pytest.fixture
def offline_sender(simulated, tmp_path, monkeypatch):
    """Mantém o fluxo operacional real, substituindo somente ODBC e transporte."""
    output = tmp_path / "output"
    output.mkdir(mode=0o700)
    local = DatabaseConfig("synthetic", "synthetic", "SQL Anywhere 17")
    monkeypatch.setattr(
        sender,
        "open_remote_connection",
        lambda config, *, connect_fn: open_connection(local, connect_fn),
    )
    settings = sender.SenderSettings(
        database=RemoteDatabaseConfig(
            DatabaseConfig(
                "synthetic",
                "synthetic",
                "SQL Anywhere 17",
                "synthetic",
                "fake",
                "localhost",
            ),
            2638,
        ),
        output_directory=output,
        sftp_host="example.invalid",
        sftp_user="synthetic",
        sftp_port=22,
        key_file=tmp_path / "unused-key",
        known_hosts=tmp_path / "unused-known-hosts",
        remote_directory="/synthetic/inbox",
        approved_companies=(1,),
    )
    connection = simulated[0]
    connection.autocommit = False
    connection.cursor.return_value.fetchone.return_value = ("snapshot",)
    second_connection = MagicMock()
    second_connection.autocommit = False
    second_connection.cursor.return_value.fetchone.return_value = ("snapshot",)
    connector = MagicMock(side_effect=[connection, second_connection])
    connector._second_connection = second_connection
    return settings, connector, MagicMock()


def test_extract_valid_dates_nulls_codes_and_identity(simulated):
    data = extractor.extract_snapshot(simulated[0], approved_companies=(1,))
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
        extractor.extract_snapshot(simulated[0], approved_companies=(1,))


def test_employee_classification_requires_validated_adapter(simulated):
    default = extractor.extract_snapshot(simulated[0], approved_companies=(1,))
    assert default["employees"][0]["situacao_funcional"] == "desconhecida"
    classified = extractor.extract_snapshot(
        simulated[0], classify_employee=lambda row: "afastado", approved_companies=(1,)
    )
    assert classified["employees"][0]["situacao_funcional"] == "afastado"
    with pytest.raises(ValueError, match="Classificação funcional"):
        extractor.extract_snapshot(
            simulated[0], classify_employee=lambda row: "CODIGO_DOMINIO_SEM_MAPA", approved_companies=(1,)
        )
    with pytest.raises(RuntimeError, match="adaptador"):
        extractor.extract_snapshot(
            simulated[0],
            approved_companies=(1,),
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
        extractor.extract_snapshot(connection, approved_companies=(1,))
    assert list(tmp_path.iterdir()) == []
    monkeypatch.setattr(
        extractor, "list_occupational_certificates", lambda *args, **kwargs: []
    )
    with pytest.raises(ValueError, match="incompleta"):
        extractor.extract_snapshot(connection, approved_companies=(1,))
    vacations.append(vacations[0].copy())
    with pytest.raises(ValueError, match="incompleta|duplicada"):
        extractor.extract_snapshot(connection, approved_companies=(1,))


def test_empty_query_is_valid_when_all_source_counts_are_zero(simulated):
    _, companies, employees, vacations, certificates = simulated
    for rows in (companies, employees, vacations, certificates):
        rows.clear()
    with pytest.raises(ValueError, match="Empresa aprovada ausente"):
        extractor.extract_snapshot(simulated[0], approved_companies=(1,))


def test_atomic_write_and_no_log_leak(simulated, tmp_path, caplog, monkeypatch):
    data = extractor.extract_snapshot(simulated[0], approved_companies=(1,))
    caplog.set_level(logging.DEBUG)
    path = extractor.write_snapshot(data, tmp_path)
    assert json.loads(path.read_text(encoding="utf-8")) == data
    assert "Pessoa Sintética" not in caplog.text
    with pytest.raises(FileExistsError):
        extractor.write_snapshot(data, tmp_path)
    assert not list(tmp_path.glob(".snapshot-*.tmp"))
    with pytest.raises(ValueError):
        extractor.write_snapshot(data, ".")


def test_end_to_end_simulated_queries_to_panel(
    simulated, offline_sender, tmp_path, monkeypatch
):
    settings, connector, transport = offline_sender
    file = sender.run_sender(settings, connect_fn=connector, transport=transport)
    data = json.loads(file.read_text(encoding="utf-8"))
    assert validate_snapshot(data) is data
    transport.send.assert_called_once_with(file, data["snapshot_id"])
    simulated[0].rollback.assert_called_once()
    simulated[0].close.assert_called_once()
    connector._second_connection.rollback.assert_called_once()
    connector._second_connection.close.assert_called_once()
    db = tmp_path / "panel.sqlite3"
    assert import_snapshot(db, data) is True
    imported = load_snapshot(db)
    assert import_snapshot(db, data) is False
    assert load_snapshot(db) == imported
    source = StoredSource(db)
    assert source.companies()[0]["name"] == "Empresa Fictícia"
    assert source.vacations()[0]["employee"] == "Pessoa Sintética"
    assert source.certificates()[0]["expiration"] is None
    assert source.vacations()[0]["functional_status"] == "desconhecida"
    assert source.certificates()[0]["functional_status"] == "desconhecida"
    assert source.unknown_employee_count() == 1
    assert load_snapshot(db)["snapshot_id"] == data["snapshot_id"]
    for name, value in {
        "IBD_WEB_ENV": "development",
        "IBD_WEB_DATA_MODE": "persistent",
        "IBD_SQLITE_PATH": str(db),
        "IBD_WEB_USER": "test",
        "IBD_WEB_PASSWORD": "synthetic_secret",
        "IBD_WEB_SESSION_SECRET": "synthetic_session_secret_longer_than_32",
        "IBD_WEB_COMPANY_AUTHORIZATION": '{"test":[1]}',
    }.items():
        monkeypatch.setenv(name, value)
    app = create_app()
    assert app.state.data_mode == "persistent"
    client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    import re

    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(
        1
    )
    assert (
        client.post(
            "/login",
            data={"user": "test", "password": "synthetic_secret", "csrf": token},
            follow_redirects=False,
        ).status_code
        == 303
    )
    assert client.get("/").status_code == 200
    vacations = client.get("/vacations?company=1")
    asos = client.get("/asos?company=1")
    assert vacations.status_code == asos.status_code == 200
    assert "Pessoa Sintética" in vacations.text
    assert "Pessoa Sintética" not in asos.text
    assert "Classificação funcional pendente" in asos.text
    assert imported["imported_at"] in vacations.text
    assert imported["imported_at"] in asos.text


@pytest.mark.parametrize(
    "failure",
    [
        "initial_isolation",
        "final_isolation",
        "rollback",
        "query",
        "incomplete",
        "duplicate",
        "contract",
        "reference",
    ],
)
def test_failed_pipeline_preserves_published_snapshot_and_sqlite(
    simulated, offline_sender, tmp_path, monkeypatch, failure, caplog
):
    settings, connector, transport = offline_sender
    connection, _, employees, vacations, _ = simulated
    previous = extractor.extract_snapshot(connection, approved_companies=(1,))
    published = extractor.write_snapshot(previous, settings.output_directory)
    published_bytes = published.read_bytes()
    # O sender atual recusa snapshots órfãos até reconciliação. Este status
    # representa uma tentativa anterior falha sem publicação remota confirmada.
    sync._status(settings.output_directory, "sender", "failed")
    db = tmp_path / "panel.sqlite3"
    import_snapshot(db, previous)
    stored = load_snapshot(db)
    employees[0]["funcionario_nome"] = "Pessoa Sintética Nova"
    if failure == "initial_isolation":
        connection.cursor.side_effect = RuntimeError("observação de isolamento indisponível")
    elif failure == "final_isolation":
        connector._second_connection.cursor.side_effect = RuntimeError("observação final indisponível")
    elif failure == "rollback":
        connection.rollback.side_effect = RuntimeError("falha sintética")
    elif failure == "query":
        monkeypatch.setattr(
            extractor,
            "list_occupational_certificates",
            MagicMock(side_effect=RuntimeError("falha sintética")),
        )
    elif failure == "incomplete":
        monkeypatch.setattr(extractor, "list_employees", lambda *args, **kwargs: [])
    elif failure == "duplicate":
        vacations.append(vacations[0].copy())
    elif failure == "contract":
        monkeypatch.setattr(extractor, "validate_snapshot", MagicMock(side_effect=ValueError("contrato inválido")))
    elif failure == "reference":
        vacations[0]["i_empregados"] = 999

    with pytest.raises(RuntimeError):
        sender.run_sender(settings, connect_fn=connector, transport=transport)

    transport.send.assert_not_called()
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()
    assert list(settings.output_directory.glob("*.snapshot.json")) == [published]
    assert published.read_bytes() == published_bytes
    assert not list(settings.output_directory.glob(".snapshot-*.tmp"))
    assert not (settings.output_directory / ".sender.lock").exists()
    status = json.loads(
        (settings.output_directory / "sender.status.json").read_text(encoding="utf-8")
    )
    assert status["status"] == "failed"
    assert status["snapshot_id"] is None
    assert "Pessoa Sintética" not in json.dumps(status, ensure_ascii=False)
    assert "Pessoa Sintética" not in caplog.text
    assert load_snapshot(db) == stored


def test_atomic_publication_failure_never_sends_or_replaces_previous(
    simulated, offline_sender, monkeypatch
):
    settings, connector, transport = offline_sender
    previous = extractor.extract_snapshot(simulated[0], approved_companies=(1,))
    published = extractor.write_snapshot(previous, settings.output_directory)
    published_bytes = published.read_bytes()
    sync._status(settings.output_directory, "sender", "failed")
    replace = extractor.os.replace

    def fail_snapshot_replace(source, target):
        if Path(target).name.endswith(".snapshot.json"):
            raise OSError("falha sintética de publicação")
        return replace(source, target)

    monkeypatch.setattr(extractor.os, "replace", fail_snapshot_replace)
    with pytest.raises(OSError, match="publicação"):
        sender.run_sender(settings, connect_fn=connector, transport=transport)

    transport.send.assert_not_called()
    simulated[0].rollback.assert_called_once()
    simulated[0].close.assert_called_once()
    connector._second_connection.rollback.assert_called_once()
    connector._second_connection.close.assert_called_once()
    assert list(settings.output_directory.glob("*.snapshot.json")) == [published]
    assert published.read_bytes() == published_bytes
    assert not list(settings.output_directory.glob(".snapshot-*.tmp"))
    assert not (settings.output_directory / ".sender.lock").exists()


def test_reject_old_and_unexpected_empty_replacement(simulated, tmp_path):
    db = tmp_path / "panel.sqlite3"
    current = extractor.extract_snapshot(simulated[0], approved_companies=(1,))
    import_snapshot(db, current)
    old = extractor.extract_snapshot(simulated[0], approved_companies=(1,))
    old["generated_at"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    with pytest.raises(ValueError, match="antigo"):
        import_snapshot(db, old)
    assert load_snapshot(db)["snapshot_id"] == current["snapshot_id"]
    empty = extractor.extract_snapshot(simulated[0], approved_companies=(1,))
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
    original = extractor.extract_snapshot(simulated[0], approved_companies=(1,))
    import_snapshot(db, original)
    changed = {
        **original,
        "companies": [{"codi_emp": 1, "nome_emp": "Outra Empresa Fictícia"}],
    }
    with pytest.raises(ValueError, match="reutilizado"):
        import_snapshot(db, changed)
    assert load_snapshot(db)["companies"] == original["companies"]
