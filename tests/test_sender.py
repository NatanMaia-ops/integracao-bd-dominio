"""Fluxo operacional simulado: nenhuma conexão ODBC ou SFTP real."""

import json
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from integracao_bd_dominio import sender, sync
from integracao_bd_dominio.config import DatabaseConfig, RemoteDatabaseConfig
from integracao_bd_dominio.database import open_connection


def snapshot():
    return {
        "snapshot_id": str(uuid4()),
        "version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "companies": [{"codi_emp": 1, "nome_emp": "Empresa Sintética"}],
        "employees": [
            {
                "codi_emp": 1,
                "i_empregados": 2,
                "i_filiais": 3,
                "nome": "Pessoa Sintética",
                "situacao_funcional": "desconhecida",
            }
        ],
        "vacations": [],
        "certificates": [],
    }


def settings(tmp_path):
    return sender.SenderSettings(
        database=RemoteDatabaseConfig(
            DatabaseConfig(
                "lab", "synthetic", "SQL Anywhere 17", "reader", "fake", "localhost"
            ),
            2638,
        ),
        output_directory=tmp_path,
        sftp_host="example.invalid",
        sftp_user="ibd",
        sftp_port=22,
        key_file=Path("unused"),
        known_hosts=Path("unused"),
        remote_directory="/private/inbox",
        approved_companies=(1,),
    )


@pytest.fixture
def simulate_database(monkeypatch):
    @contextmanager
    def open_simulated(config, *, connect_fn):
        assert connect_fn is not None
        with open_connection(
            DatabaseConfig("lab", "synthetic", "SQL Anywhere 17"), connect_fn
        ) as connection:
            yield connection

    monkeypatch.setattr(sender, "open_remote_connection", open_simulated)


def _fake_connection(*, autocommit: bool = False):
    connection = MagicMock()
    connection.autocommit = autocommit
    connection.cursor.return_value.fetchone.return_value = ("snapshot",)
    return connection


def test_daily_cli_extracts_once_and_closes_read_session(tmp_path, simulate_database):
    conn1, conn2 = _fake_connection(), _fake_connection()
    connector = MagicMock(side_effect=[conn1, conn2])
    transport = MagicMock()
    data = snapshot()
    extractor = MagicMock(return_value=data)
    result = sender.run_sender(
        settings(tmp_path),
        connect_fn=connector,
        transport=transport,
        extract_fn=extractor,
    )
    assert result.name == f"{data['snapshot_id']}.snapshot.json"
    for conn in (conn1, conn2):
        assert conn.cursor.return_value.execute.call_count == 1
        conn.cursor.return_value.execute.assert_any_call(
            "SELECT CONNECTION_PROPERTY('isolation_level')"
        )
        assert conn.cursor.return_value.close.call_count == 1
        conn.rollback.assert_called_once()
        conn.close.assert_called_once()
    transport.send.assert_called_once_with(result, data["snapshot_id"])
    assert (
        sender.run_sender(
            settings(tmp_path),
            connect_fn=connector,
            transport=transport,
            extract_fn=extractor,
        )
        is None
    )
    assert connector.call_count == 2
    assert "Pessoa Sintética" not in (tmp_path / "sender.status.json").read_text()


def test_failed_transfer_requires_reconciliation_without_new_query(
    tmp_path, simulate_database
):
    connector = MagicMock(side_effect=[_fake_connection(), _fake_connection()])
    transport = MagicMock()
    transport.send.side_effect = RuntimeError("transporte indisponível")
    data = snapshot()
    with pytest.raises(RuntimeError):
        sender.run_sender(
            settings(tmp_path),
            connect_fn=connector,
            transport=transport,
            extract_fn=lambda _: data,
        )
    assert (
        json.loads((tmp_path / "sender.status.json").read_text())["snapshot_id"]
        == data["snapshot_id"]
    )
    transport.send.side_effect = None
    with pytest.raises(RuntimeError, match="reconciliação"):
        sender.run_sender(settings(tmp_path), connect_fn=connector, transport=transport)
    assert connector.call_count == 2
    assert transport.send.call_count == 1
    assert len(list(tmp_path.glob("*.snapshot.json"))) == 1


def test_connection_failure_and_isolation_failure_close_resources(
    tmp_path, simulate_database
):
    connector = MagicMock(side_effect=RuntimeError("secret=hidden"))
    with pytest.raises(RuntimeError):
        sender.run_sender(
            settings(tmp_path), connect_fn=connector, transport=MagicMock()
        )
    assert (
        json.loads((tmp_path / "sender.status.json").read_text())["status"] == "failed"
    )
    connection = _fake_connection()
    connection.cursor.side_effect = RuntimeError("isolation unavailable")
    with pytest.raises(RuntimeError):
        sender.run_sender(
            settings(tmp_path), connect_fn=lambda _: connection, transport=MagicMock()
        )
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()


def test_sender_lock_blocks_concurrent_run(tmp_path, simulate_database):
    connector = MagicMock()
    with (
        sync.exclusive_run(tmp_path, "sender"),
        pytest.raises(RuntimeError, match="simultânea"),
    ):
        sender.run_sender(
            settings(tmp_path), connect_fn=connector, transport=MagicMock()
        )
    connector.assert_not_called()


@pytest.fixture
def approved_environment(tmp_path, monkeypatch):
    values = {
        "IBD_EXTRACTION_COMPANIES": "[1]",
        "IBD_DB_READ_ONLY_VERIFIED": "yes",
        "IBD_DB_SNAPSHOT_ISOLATION_VERIFIED": "yes",
        "IBD_DB_SERVER": "lab",
        "IBD_DB_NAME": "synthetic",
        "IBD_DB_DRIVER": "SQL Anywhere 17",
        "IBD_DB_USER": "reader",
        "IBD_DB_PASSWORD": "fake",
        "IBD_DB_HOST": "localhost",
        "IBD_DB_PORT": "2638",
        "IBD_APPROVED_DB_SERVER": "lab",
        "IBD_APPROVED_DB_NAME": "synthetic",
        "IBD_APPROVED_DB_HOST": "localhost",
        "IBD_APPROVED_DB_PORT": "2638",
        "IBD_APPROVED_DB_DRIVER": "SQL Anywhere 17",
        "IBD_SFTP_HOST": "example.invalid",
        "IBD_SFTP_USER": "ibd",
        "IBD_SFTP_REMOTE_DIRECTORY": "/private/inbox",
        "IBD_APPROVED_SFTP_HOST": "example.invalid",
        "IBD_APPROVED_SFTP_USER": "ibd",
        "IBD_APPROVED_REMOTE_DIRECTORY": "/private/inbox",
        "IBD_SFTP_PORT": "22",
        "IBD_SFTP_KEY_FILE": str(tmp_path / "key"),
        "IBD_SFTP_KNOWN_HOSTS": str(tmp_path / "known"),
        "IBD_SNAPSHOT_OUTPUT_DIR": str(tmp_path),
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def test_config_requires_exact_sftp_destination(approved_environment, monkeypatch):
    assert sender.SenderSettings.from_env().sftp_host == "example.invalid"
    monkeypatch.setenv("IBD_APPROVED_SFTP_HOST", "other.invalid")
    with pytest.raises(ValueError, match="não autorizado"):
        sender.SenderSettings.from_env()


@pytest.mark.parametrize(
    "field,value",
    [
        ("HOST", "other.invalid"),
        ("PORT", "2639"),
        ("SERVER", "outro_servidor"),
        ("NAME", "outro_banco"),
        ("DRIVER", "outro driver"),
    ],
)
def test_config_requires_exact_db_destination(
    approved_environment, monkeypatch, field, value
):
    monkeypatch.setenv(f"IBD_APPROVED_DB_{field}", value)
    with pytest.raises(ValueError, match="Origem ODBC não autorizada"):
        sender.SenderSettings.from_env()


@pytest.mark.parametrize(
    "name",
    [
        "IBD_DB_HOST",
        "IBD_DB_PORT",
        "IBD_DB_USER",
        "IBD_APPROVED_DB_DRIVER",
        "IBD_DB_READ_ONLY_VERIFIED",
        "IBD_DB_SNAPSHOT_ISOLATION_VERIFIED",
    ],
)
def test_missing_remote_configuration_is_rejected(
    approved_environment, monkeypatch, name
):
    monkeypatch.delenv(name)
    with pytest.raises(ValueError):
        sender.SenderSettings.from_env()


def test_even_approved_settings_cannot_open_remote_or_start_sender(
    approved_environment, tmp_path, monkeypatch
):
    connect = MagicMock()
    pipeline = MagicMock()
    monkeypatch.setattr(sender, "run_daily_sender", pipeline)
    with pytest.raises(RuntimeError, match="política protegida ausente"):
        sender.run_sender(sender.SenderSettings.from_env(), connect_fn=connect)
    connect.assert_not_called()
    pipeline.assert_not_called()
    assert list(tmp_path.iterdir()) == []


def test_cli_does_not_print_sensitive_exception(monkeypatch, capsys):
    monkeypatch.setattr(sender.SenderSettings, "from_env", lambda: settings(Path(".")))
    monkeypatch.setattr(
        sender, "run_sender", MagicMock(side_effect=RuntimeError("PWD=secret"))
    )
    with pytest.raises(SystemExit) as error:
        sender.main()
    output = capsys.readouterr()
    assert "secret" not in str(error.value) + output.err + output.out
