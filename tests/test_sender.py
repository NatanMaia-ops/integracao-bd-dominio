"""Fluxo operacional simulado: nenhuma conexão ODBC ou SFTP real."""

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from integracao_bd_dominio import sender, sync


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
    from integracao_bd_dominio.config import DatabaseConfig

    return sender.SenderSettings(
        database=DatabaseConfig(
            "lab", "synthetic", "driver", "reader", "fake", "localhost"
        ),
        output_directory=tmp_path,
        sftp_host="example.invalid",
        sftp_user="ibd",
        sftp_port=22,
        key_file=Path("unused"),
        known_hosts=Path("unused"),
        remote_directory="/private/inbox",
    )


def test_daily_cli_extracts_once_and_closes_read_session(tmp_path):
    connection = MagicMock()
    connection.cursor.return_value.fetchone.return_value = ("snapshot",)
    connector = MagicMock(return_value=connection)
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
    assert connection.cursor.return_value.execute.call_count == 3
    connection.cursor.return_value.execute.assert_any_call(
        "SELECT CONNECTION_PROPERTY('isolation_level')"
    )
    assert connection.cursor.return_value.close.call_count == 3
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()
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
    connector.assert_called_once()
    assert "Pessoa Sintética" not in (tmp_path / "sender.status.json").read_text()


def test_failed_transfer_resends_same_file_without_new_query(tmp_path):
    connection = MagicMock()
    connection.cursor.return_value.fetchone.return_value = ("snapshot",)
    connector = MagicMock(return_value=connection)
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
    result = sender.run_sender(
        settings(tmp_path), connect_fn=connector, transport=transport
    )
    assert result.name == f"{data['snapshot_id']}.snapshot.json"
    connector.assert_called_once()
    assert len(list(tmp_path.glob("*.snapshot.json"))) == 1


def test_connection_failure_and_isolation_failure_close_resources(tmp_path):
    connector = MagicMock(side_effect=RuntimeError("secret=hidden"))
    with pytest.raises(RuntimeError):
        sender.run_sender(
            settings(tmp_path), connect_fn=connector, transport=MagicMock()
        )
    assert (
        json.loads((tmp_path / "sender.status.json").read_text())["status"] == "failed"
    )
    connection = MagicMock()
    connection.set_attr.side_effect = RuntimeError("snapshot unavailable")
    with pytest.raises(RuntimeError):
        sender.run_sender(
            settings(tmp_path), connect_fn=lambda _: connection, transport=MagicMock()
        )
    connection.cursor.assert_not_called()
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()


def test_sender_lock_blocks_concurrent_run(tmp_path):
    connector = MagicMock()
    with (
        sync.exclusive_run(tmp_path, "sender"),
        pytest.raises(RuntimeError, match="simultânea"),
    ):
        sender.run_sender(
            settings(tmp_path), connect_fn=connector, transport=MagicMock()
        )
    connector.assert_not_called()


def test_config_requires_approval_and_exact_destination(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        sender.SenderSettings.from_env()
    values = {
        "IBD_DB_READ_ONLY_VERIFIED": "yes",
        "IBD_DB_SNAPSHOT_ISOLATION_VERIFIED": "yes",
        "IBD_DB_SERVER": "lab",
        "IBD_DB_NAME": "synthetic",
        "IBD_DB_DRIVER": "driver",
        "IBD_DB_USER": "reader",
        "IBD_DB_PASSWORD": "fake",
        "IBD_DB_HOST": "localhost",
        "IBD_APPROVED_DB_SERVER": "lab",
        "IBD_APPROVED_DB_NAME": "synthetic",
        "IBD_APPROVED_DB_HOST": "localhost",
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
    assert sender.SenderSettings.from_env().sftp_host == "example.invalid"
    monkeypatch.setenv("IBD_APPROVED_SFTP_HOST", "other.invalid")
    with pytest.raises(ValueError, match="não autorizado"):
        sender.SenderSettings.from_env()


def test_cli_does_not_print_sensitive_exception(monkeypatch, capsys):
    monkeypatch.setattr(sender.SenderSettings, "from_env", lambda: settings(Path(".")))
    monkeypatch.setattr(
        sender, "run_sender", MagicMock(side_effect=RuntimeError("PWD=secret"))
    )
    with pytest.raises(SystemExit):
        sender.main()
    assert "secret" not in capsys.readouterr().err
