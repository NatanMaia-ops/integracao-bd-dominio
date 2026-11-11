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
