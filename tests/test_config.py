from dataclasses import FrozenInstanceError

import pytest

from integracao_bd_dominio.config import DatabaseConfig


def test_database_config_creation():
    config = DatabaseConfig(
        server="srvcontabil",
        database="contabil",
        driver="SQL Anywhere 17",
    )

    assert config.server == "srvcontabil"
    assert config.database == "contabil"
    assert config.driver == "SQL Anywhere 17"


def test_database_config_is_immutable():
    config = DatabaseConfig(
        server="srvcontabil",
        database="contabil",
        driver="SQL Anywhere 17",
    )

    with pytest.raises(FrozenInstanceError):
        config.server = "outro_servidor"


@pytest.mark.parametrize(
    "server,database,driver",
    [
        ("", "contabil", "SQL Anywhere 17"),
        ("srvcontabil", "", "SQL Anywhere 17"),
        ("srvcontabil", "contabil", ""),
        ("   ", "contabil", "SQL Anywhere 17"),
        (None, "contabil", "SQL Anywhere 17"),
    ],
)
def test_database_config_rejects_invalid_values(server, database, driver):
    with pytest.raises(ValueError):
        DatabaseConfig(
            server=server,
            database=database,
            driver=driver,
        )


def test_database_config_from_env(monkeypatch):
    monkeypatch.setenv("IBD_DB_SERVER", "srvcontabil")
    monkeypatch.setenv("IBD_DB_NAME", "contabil")
    monkeypatch.setenv("IBD_DB_DRIVER", "SQL Anywhere 17")

    config = DatabaseConfig.from_env()

    assert config.server == "srvcontabil"
    assert config.database == "contabil"
    assert config.driver == "SQL Anywhere 17"


def test_database_config_from_env_missing_variable(monkeypatch):
    monkeypatch.delenv("IBD_DB_SERVER", raising=False)
    monkeypatch.setenv("IBD_DB_NAME", "contabil")
    monkeypatch.setenv("IBD_DB_DRIVER", "SQL Anywhere 17")

    with pytest.raises(ValueError):
        DatabaseConfig.from_env()


def test_database_config_reads_credentials_without_exposing_them(monkeypatch):
    monkeypatch.setenv("IBD_DB_SERVER", "IBD_ATUAL")
    monkeypatch.setenv("IBD_DB_NAME", "contabil_atual")
    monkeypatch.setenv("IBD_DB_DRIVER", "SQL Anywhere 17")
    monkeypatch.setenv("IBD_DB_HOST", "127.0.0.1")
    monkeypatch.setenv("IBD_DB_USER", "leitor_sintetico")
    monkeypatch.setenv("IBD_DB_PASSWORD", "segredo_sintetico")

    config = DatabaseConfig.from_env()

    assert config.user == "leitor_sintetico"
    assert config.password == "segredo_sintetico"
    assert config.host == "127.0.0.1"
    assert "segredo_sintetico" not in repr(config)


def test_database_config_requires_user_and_password_together():
    with pytest.raises(ValueError):
        DatabaseConfig("IBD_ATUAL", "contabil_atual", "SQL Anywhere 17", user="leitor")
