import os
import re
import sqlite3
import stat
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from integracao_bd_dominio.snapshots import (
    apply_sqlite_permissions,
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


@pytest.mark.skipif(os.name == "nt", reason="Permissões POSIX")
def test_sqlite_default_mode_is_private(tmp_path, monkeypatch):
    monkeypatch.delenv("IBD_SQLITE_READ_GID", raising=False)
    path = tmp_path / "panel.sqlite3"
    import_snapshot(path, snapshot())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name == "nt", reason="Permissões POSIX")
def test_sqlite_explicit_group_gets_read_only_access(tmp_path, monkeypatch):
    gid = os.getgid()
    if gid <= 0:
        pytest.skip("GID atual não é positivo")
    monkeypatch.setenv("IBD_SQLITE_READ_GID", str(gid))
    path = tmp_path / "panel.sqlite3"
    import_snapshot(path, snapshot())
    assert path.stat().st_gid == gid
    assert stat.S_IMODE(path.stat().st_mode) == 0o640


@pytest.mark.skipif(os.name == "nt", reason="Permissões POSIX")
@pytest.mark.parametrize(
    "value", ["", "0", "-1", "abc", " 10001", "١", str(2**32), "9" * 100]
)
def test_invalid_group_is_rejected_before_import(tmp_path, monkeypatch, value):
    path = tmp_path / "panel.sqlite3"
    before = snapshot()
    monkeypatch.delenv("IBD_SQLITE_READ_GID", raising=False)
    import_snapshot(path, before)
    monkeypatch.setenv("IBD_SQLITE_READ_GID", value)
    with pytest.raises(ValueError, match="IBD_SQLITE_READ_GID"):
        import_snapshot(path, snapshot())
    assert load_snapshot(path)["snapshot_id"] == before["snapshot_id"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name == "nt", reason="Permissões POSIX")
def test_unknown_group_is_rejected_before_import(tmp_path, monkeypatch):
    import grp

    path = tmp_path / "panel.sqlite3"
    before = snapshot()
    monkeypatch.delenv("IBD_SQLITE_READ_GID", raising=False)
    import_snapshot(path, before)
    monkeypatch.setenv("IBD_SQLITE_READ_GID", "10001")
    monkeypatch.setattr(
        grp,
        "getgrgid",
        lambda *_: (_ for _ in ()).throw(KeyError("synthetic")),
    )
    with pytest.raises(ValueError, match="não identifica um grupo"):
        import_snapshot(path, snapshot())
    assert load_snapshot(path)["snapshot_id"] == before["snapshot_id"]


@pytest.mark.skipif(os.name == "nt", reason="Permissões POSIX")
def test_chown_failure_leaves_file_private(tmp_path, monkeypatch):
    from integracao_bd_dominio import snapshots

    path = tmp_path / "panel.sqlite3"
    path.write_bytes(b"synthetic")
    path.chmod(0o666)
    monkeypatch.setattr(
        snapshots.os,
        "chown",
        lambda *_: (_ for _ in ()).throw(PermissionError("synthetic")),
    )
    monkeypatch.setattr(snapshots, "_sqlite_read_gid", lambda: path.stat().st_gid + 1)
    with pytest.raises(PermissionError):
        apply_sqlite_permissions(path, read_gid=path.stat().st_gid + 1)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name == "nt", reason="Permissões POSIX")
def test_final_chmod_failure_leaves_file_private(tmp_path, monkeypatch):
    from integracao_bd_dominio import snapshots

    path = tmp_path / "panel.sqlite3"
    path.write_bytes(b"synthetic")
    path.chmod(0o666)
    original_chmod = type(path).chmod

    def reject_group_mode(self, mode, *args, **kwargs):
        if self == path and mode == 0o640:
            raise PermissionError("synthetic")
        return original_chmod(self, mode, *args, **kwargs)

    monkeypatch.setattr(type(path), "chmod", reject_group_mode)
    monkeypatch.setattr(snapshots, "_sqlite_read_gid", lambda: path.stat().st_gid)
    with pytest.raises(PermissionError):
        apply_sqlite_permissions(path, read_gid=path.stat().st_gid)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name == "nt", reason="Permissões POSIX")
def test_group_override_requires_matching_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("IBD_SQLITE_READ_GID", raising=False)
    path = tmp_path / "panel.sqlite3"
    path.write_bytes(b"synthetic")
    with pytest.raises(ValueError, match="mudou durante"):
        apply_sqlite_permissions(path, read_gid=path.stat().st_gid or 1)


def test_windows_permission_policy_does_not_change_sqlite(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("Comportamento Windows")
    path = tmp_path / "panel.sqlite3"
    path.write_bytes(b"synthetic")
    monkeypatch.setenv("IBD_SQLITE_READ_GID", "not-a-gid")
    apply_sqlite_permissions(path)
    assert path.read_bytes() == b"synthetic"


def test_permission_failure_before_commit_rolls_back_initial_snapshot(
    tmp_path, monkeypatch
):
    from integracao_bd_dominio import snapshots

    path = tmp_path / "panel.sqlite3"
    monkeypatch.delenv("IBD_SQLITE_READ_GID", raising=False)
    data = snapshot()
    monkeypatch.setattr(
        snapshots,
        "apply_sqlite_permissions",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(PermissionError("synthetic")),
    )
    with pytest.raises(PermissionError):
        import_snapshot(path, data)
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT name FROM sqlite_master WHERE name = 'snapshot_meta'").fetchone() is None
    assert load_snapshot(path) is None
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    "change",
    [
        {"version": 3},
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
        "IBD_WEB_COMPANY_AUTHORIZATION": '{"test":[1]}',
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
    assert "Nenhum snapshot disponível" in client.get("/").text
    assert "Pessoa Fictícia" not in client.get("/vacations").text
    old = snapshot(generated_at=(datetime.now(UTC) - timedelta(days=3)).isoformat())
    import_snapshot(path, old)
    assert source.update_state() == "Atualizado"
    assert source.companies() == [{"id": 1, "name": "Empresa Sintética"}]
    assert source.vacations()[0]["functional_status"] == "desconhecida"
    assert source.certificates()[0]["expiration"] is None
    assert source.last_sync() == load_snapshot(path)["imported_at"]
    assert "geração informada do snapshot está fora da janela" in client.get("/").text
    assert "Pessoa Sintética" in client.get("/vacations").text
    assert "geração informada do snapshot está fora da janela" in client.get("/vacations").text
    assert "geração informada do snapshot está fora da janela" in client.get("/asos").text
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
