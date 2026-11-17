import re
import sqlite3
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from integracao_bd_dominio.snapshots import (
    import_snapshot,
    load_snapshot,
)
from integracao_bd_dominio.stored_data import StoredSource
from integracao_bd_dominio.web import create_app


def snapshot(**changes):
    data = {
        "snapshot_id": str(uuid4()),
        "version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "companies": [{"codi_emp": 1, "nome_emp": "Empresa Sintética"}],
        "employees": [
            {
                "codi_emp": 1,
                "i_empregados": 2,
                "i_filiais": 1,
                "nome": "Pessoa Sintética",
                "situacao_funcional": None,
            }
        ],
        "vacations": [
            {
                "codi_emp": 1,
                "i_empregados": 2,
                "i_ferias_aquisitivos": 3,
                "data_inicio": "2025-01-01",
                "data_fim": "2025-12-31",
                "limite_para_gozo": None,
            }
        ],
        "certificates": [
            {
                "codi_emp": 1,
                "i_empregados": 2,
                "i_atestado_ocupacional": 4,
                "data": "2026-01-01",
                "tipo": "X",
                "data_vencimento": None,
            }
        ],
    }
    data.update(changes)
    return data


def test_valid_import_repeat_and_empty_snapshot(tmp_path):
    path = tmp_path / "snapshot.sqlite3"
    first = snapshot()
    assert import_snapshot(path, first) is True
    assert import_snapshot(path, first) is False
    assert load_snapshot(path)["employees"] == first["employees"]
    empty = snapshot(
        generated_at=(
            datetime.fromisoformat(first["generated_at"]) + timedelta(seconds=1)
        ).isoformat(),
        companies=[],
        employees=[],
        vacations=[],
        certificates=[],
    )
    assert (
        import_snapshot(
            path,
            empty,
            allow_empty=True,
            authorization_reason="teste sintético controlado",
        )
        is True
    )
    assert load_snapshot(path)["employees"] == []
    assert load_snapshot(path)["snapshot_id"] == empty["snapshot_id"]


@pytest.mark.parametrize(
    "change",
    [
        {"version": 2},
        {
            "employees": [
                {
                    "codi_emp": 1,
                    "i_empregados": 2,
                    "i_filiais": 1,
                    "nome": "Pessoa",
                    "situacao_funcional": "codigo_sem_mapeamento",
                }
            ]
        },
        {
            "companies": [
                {"codi_emp": 1, "nome_emp": "A"},
                {"codi_emp": 1, "nome_emp": "B"},
            ]
        },
        {
            "certificates": [
                {
                    "codi_emp": 1,
                    "i_empregados": 2,
                    "i_atestado_ocupacional": 4,
                    "data": None,
                    "tipo": None,
                    "data_vencimento": "invalid",
                }
            ]
        },
        {
            "vacations": [
                {
                    "codi_emp": 1,
                    "i_empregados": 9,
                    "i_ferias_aquisitivos": 3,
                    "data_inicio": None,
                    "data_fim": None,
                    "limite_para_gozo": None,
                }
            ]
        },
    ],
)
def test_invalid_snapshot_keeps_previous_data(tmp_path, change):
    path = tmp_path / "snapshot.sqlite3"
    good = snapshot()
    import_snapshot(path, good)
    with pytest.raises(ValueError):
        import_snapshot(path, snapshot(**change))
    assert load_snapshot(path)["snapshot_id"] == good["snapshot_id"]


def test_sqlite_failure_rolls_back(tmp_path):
    path = tmp_path / "snapshot.sqlite3"
    good = snapshot()
    import_snapshot(path, good)
    broken = snapshot(
        generated_at=(
            datetime.fromisoformat(good["generated_at"]) + timedelta(seconds=1)
        ).isoformat()
    )
    # A falha precisa ocorrer dentro da transação, após a remoção tentativa.
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TRIGGER fail_insert BEFORE INSERT ON snapshot_rows BEGIN SELECT RAISE(ABORT, 'failure'); END"
    )
    conn.commit()
    conn.close()
    with pytest.raises(sqlite3.Error):
        import_snapshot(path, broken)
    assert load_snapshot(path)["snapshot_id"] == good["snapshot_id"]


def test_stored_source_and_web_modes(tmp_path, monkeypatch):
    path = tmp_path / "snapshot.sqlite3"
    for name, value in {
        "IBD_WEB_USER": "test",
        "IBD_WEB_PASSWORD": "synthetic_secret",
        "IBD_WEB_SESSION_SECRET": "synthetic_session_secret_longer_than_32",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "persistent")
    monkeypatch.setenv("IBD_SQLITE_PATH", str(path))
    source = StoredSource(path)
    assert source.update_state() == "Ainda não importado"
    assert source.companies() == []
    app = create_app()
    assert app.state.data_mode == "persistent"
    client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    assert client.get("/health").json()["mode"] == "persistent"
    login = client.get("/login")
    csrf = re.search(r'name="csrf" value="([^"]+)"', login.text).group(1)
    client.post(
        "/login", data={"user": "test", "password": "synthetic_secret", "csrf": csrf}
    )
    assert "Ainda não importado" in client.get("/").text
    assert "Pessoa Fictícia" not in client.get("/vacations").text
    old = snapshot(generated_at=(datetime.now(UTC) - timedelta(days=3)).isoformat())
    import_snapshot(path, old)
    assert source.update_state() == "Dados desatualizados"
    assert source.companies() == [{"id": 1, "name": "Empresa Sintética"}]
    assert source.vacations()[0]["functional_status"] == "desconhecida"
    assert source.certificates()[0]["expiration"] is None
    assert source.last_sync() == load_snapshot(path)["imported_at"]
    assert "Dados desatualizados" in client.get("/").text
    assert "Pessoa Sintética" in client.get("/vacations").text
    assert "Dados desatualizados" in client.get("/vacations").text
    assert "Dados desatualizados" in client.get("/asos").text
    assert "Pessoa Fictícia" not in client.get("/asos").text
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "demo")
    assert create_app().state.data_mode == "demo"


def test_reject_database_inside_repository():
    with pytest.raises(ValueError):
        import_snapshot("snapshot.sqlite3", snapshot())


def test_readonly_connection_allows_select_but_rejects_write(tmp_path):
    import sqlite3

    from integracao_bd_dominio.snapshots import _open_readonly

    path = tmp_path / "readonly.sqlite3"

    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE example (id INTEGER PRIMARY KEY, value TEXT)")
        connection.execute(
            "INSERT INTO example (value) VALUES (?)",
            ("original",),
        )

    connection = _open_readonly(path)

    try:
        rows = connection.execute("SELECT value FROM example").fetchall()

        assert [row["value"] for row in rows] == ["original"]

        with pytest.raises(sqlite3.OperationalError):
            connection.execute(
                "INSERT INTO example (value) VALUES (?)",
                ("modified",),
            )
    finally:
        connection.close()

    with sqlite3.connect(path) as connection:
        count = connection.execute("SELECT COUNT(*) FROM example").fetchone()[0]

    assert count == 1


def test_readonly_connection_does_not_create_missing_database(tmp_path):
    import sqlite3

    from integracao_bd_dominio.snapshots import _open_readonly

    path = tmp_path / "missing.sqlite3"

    assert not path.exists()

    with pytest.raises(sqlite3.OperationalError):
        _open_readonly(path)

    assert not path.exists()
