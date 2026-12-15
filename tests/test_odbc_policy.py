from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from traceback import format_exception
from unittest.mock import MagicMock

import pyodbc
import pytest

from integracao_bd_dominio import config, database, odbc_policy, sender
from integracao_bd_dominio.config import DatabaseConfig, RemoteDatabaseConfig
from integracao_bd_dominio.odbc_policy import RemotePolicy

# Certificado público criado para estes testes. A chave não faz parte do projeto.
_ANCHOR = b"""-----BEGIN CERTIFICATE-----
MIIC0jCCAbqgAwIBAgIJAP1jRAIq5kUoMA0GCSqGSIb3DQEBCwUAMB4xHDAaBgNVBAMTE0lCRCBP
ZmZsaW5lIFRlc3QgQ0EwHhcNMjYxMTE5MTc1NTMxWhcNMzQxMTIwMTc1NTMxWjAeMRwwGgYDVQQD
ExNJQkQgT2ZmbGluZSBUZXN0IENBMIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA5ERw
WgCHLviloEnZmuxLY8gcSO1GSNS9qI1IC+CzI8mg9C680Y7dmFiyqivXlWS/BlDZr1f4uVqxceRm
A2UXjF0bffVc3iRon83K+wFvW1U1ivkHF2M9cfQYudOlEcfckSLPAhpOp49prqKtDue1yKUzNwhd
We9Z9BuJ8JvyQ7WDP5DrxE5b0iDBC7YowzncRyG3NguXLDBbom/THopigWKFyZCIQ52qESHpJM4K
RTD/syyk4V/UMGxELg5fGMJ+clmD5VQAzXxkt+LPfWh2B33BF9rdHCnvgWVDvabbHP7nD6jAPkzY
qTDSacS+sl5jZViYJubZpzwrHKkDeon4IQIDAQABoxMwETAPBgNVHRMBAf8EBTADAQH/MA0GCSqG
SIb3DQEBCwUAA4IBAQB+6lkomtGDq5J9tdtp/ajRWDsm9VK8/N7ubGVU6uPr+oFg/igoerg0DDy3
MbfpqB6u4VwqNFiy23dvAhH5ZeoEHfwfslWBIq10IjD8zx06VYoXe669SdH9igcbPodf8+pybK1/
Qi38KoLbsE/Qj48osTLPgWOqB7mBkkXOD2UFGX0C98IMGrK5SLu0Gho+VXo7vVcj38+OUIIRFnvI
ZSVBKxhemjSen+OVAfI5baB+lIluoryVfCC8gdDDuOitzk5Trmnozd7WIH/Fbunnv+RkFUFruM2u
nYyNjCx/pkibzNY/PfrJGKZh4yW8JV+zGkt2mAAOZO8xPOYpGVEowTP4
-----END CERTIFICATE-----
"""


@pytest.fixture
def remote():
    return RemoteDatabaseConfig(
        DatabaseConfig(
            "ibd_lab", "synthetic", "SQL Anywhere 17", "reader", "fake", "lab.example"
        ),
        2638,
    )


@pytest.fixture
def policy(tmp_path, remote, monkeypatch):
    monkeypatch.delenv("SQLCONNECT", raising=False)
    anchor = tmp_path / "lab-ca.pem"
    anchor.write_bytes(_ANCHOR)
    return RemotePolicy(
        server=remote.database.server,
        database=remote.database.database,
        driver=remote.database.driver,
        host="lab.example",
        port=remote.port,
        certificate_name="sql.lab.example",
        trust_anchor=anchor,
        anchor_sha256=sha256(_ANCHOR).hexdigest(),
        login_seconds=12,
        tcp_seconds=4,
        first_reply_seconds=5,
        request_seconds=15,
    )


def test_prepared_parameters_require_tls_and_explicit_timeouts(remote, policy):
    string, kwargs = database._remote_connection_parameters(remote, policy)
    assert (
        "LINKS=TCPIP(HOST=lab.example;PORT=2638;DoBroadcast=NONE;VERIFY=YES;TO=4)"
        in string
    )
    assert ";ASTART=NO;AppConnTimeout=5;" in string
    assert string.endswith(
        f";ENC=TLS(TRUSTED_CERTIFICATE={policy.trust_anchor};"
        "CERTIFICATE_NAME=sql.lab.example;MIN_TLS_VERSION=1.2)"
    )
    assert kwargs == {"timeout": 12}


@pytest.mark.parametrize(
    "name,value",
    [
        ("IBD_DB_TLS_MODE", "disable"),
        ("IBD_DB_TLS_SERVER_NAME", "outro.example"),
        ("IBD_APPROVED_DB_TLS_CA", "none"),
        ("SQLCONNECT", "ENC=NONE"),
    ],
)
def test_environment_cannot_override_protected_tls(
    remote, policy, monkeypatch, name, value
):
    monkeypatch.setenv(name, value)
    monkeypatch.setattr(odbc_policy, "APPROVED_REMOTE_POLICY", policy)
    connector = MagicMock()
    with pytest.raises(ValueError, match="Sobrescrita"):
        database.open_remote_connection(remote, connect_fn=connector)
    connector.assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [
        {"certificate_name": None},
        {"certificate_name": "*.example"},
        {"trust_anchor": None},
        {"trust_anchor": Path("none")},
        {"anchor_sha256": ""},
        {"login_seconds": None},
        {"login_seconds": -1},
        {"login_seconds": 61},
        {"login_seconds": 8},
        {"tcp_seconds": 0},
        {"first_reply_seconds": True},
        {"request_seconds": None},
        {"request_seconds": 0},
        {"request_seconds": 301},
    ],
)
def test_tls_and_timeout_policy_rejects_incomplete_or_invalid_values(policy, changes):
    with pytest.raises(ValueError):
        replace(policy, **changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"host": "outro.example"},
        {"port": 2639},
        {"server": "outro"},
        {"database": "outro"},
        {"driver": "outro"},
    ],
)
def test_local_authorization_cannot_override_protected_destination(
    remote, policy, monkeypatch, changes
):
    monkeypatch.setattr(
        odbc_policy, "APPROVED_REMOTE_POLICY", replace(policy, **changes)
    )
    connector = MagicMock()
    with pytest.raises(ValueError, match="política protegida"):
        database.open_remote_connection(remote, connect_fn=connector)
    connector.assert_not_called()


@pytest.mark.parametrize("change", ["missing", "digest", "pem-invalido", "chave"])
def test_missing_or_unapproved_anchor_is_rejected_before_connect(
    remote, policy, monkeypatch, change
):
    if change == "missing":
        policy = replace(
            policy, trust_anchor=policy.trust_anchor.with_name("missing.pem")
        )
    elif change == "digest":
        policy = replace(policy, anchor_sha256="0" * 64)
    else:
        contents = (
            b"-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n"
            if change == "pem-invalido"
            else _ANCHOR
            + b"-----BEGIN PRIVATE KEY-----\nFAKE\n-----END PRIVATE KEY-----\n"
        )
        policy.trust_anchor.write_bytes(contents)
        policy = replace(policy, anchor_sha256=sha256(contents).hexdigest())
    monkeypatch.setattr(odbc_policy, "APPROVED_REMOTE_POLICY", policy)
    connector = MagicMock()
    with pytest.raises(ValueError, match="Âncora TLS") as error:
        database.open_remote_connection(remote, connect_fn=connector)
    assert str(policy.trust_anchor) not in "".join(format_exception(error.value))
    connector.assert_not_called()


def test_even_complete_policy_cannot_connect(remote, policy, monkeypatch):
    monkeypatch.setattr(odbc_policy, "APPROVED_REMOTE_POLICY", policy)
    connector = MagicMock()
    with pytest.raises(RuntimeError, match="homologação conectada pendente"):
        database.open_remote_connection(remote, connect_fn=connector)
    connector.assert_not_called()


def test_sender_with_complete_policy_cannot_reach_native_odbc_or_pipeline(
    remote, policy, monkeypatch, tmp_path
):
    monkeypatch.setattr(odbc_policy, "APPROVED_REMOTE_POLICY", policy)
    connector = MagicMock()
    pipeline = MagicMock()
    monkeypatch.setattr(pyodbc, "connect", connector)
    monkeypatch.setattr(sender, "run_daily_sender", pipeline)
    settings = sender.SenderSettings(
        database=remote,
        output_directory=tmp_path,
        sftp_host="example.invalid",
        sftp_user="synthetic",
        sftp_port=22,
        key_file=Path("unused"),
        known_hosts=Path("unused"),
        remote_directory="/synthetic",
    )
    # Sem escopo administrativo, o sender recusa antes de qualquer conexão.
    with pytest.raises(ValueError, match="Escopo de empresas"):
        sender.run_sender(settings)
    connector.assert_not_called()
    pipeline.assert_not_called()
    monkeypatch.setenv("IBD_EXTRACTION_COMPANIES", "[1]")
    settings = replace(
        settings, approved_companies=config.extraction_companies_from_env()
    )
    with pytest.raises(RuntimeError, match="homologação conectada pendente"):
        sender.run_sender(settings)
    connector.assert_not_called()
    pipeline.assert_not_called()


@pytest.fixture
def session(policy):
    connection = MagicMock()
    connection.autocommit = False
    connection.cursor.return_value.fetchone.return_value = (
        policy.server,
        policy.database,
        "rsa_tls",
        str(policy.request_seconds),
    )
    return connection


def test_simulated_session_verifies_tls_identity_timeout_and_rolls_back(
    session, policy
):
    with database._verified_remote_session(session, policy) as connection:
        assert connection is session
        session.rollback.assert_called_once()
    cursor = session.cursor.return_value
    cursor.execute.assert_called_once_with(database._REMOTE_SESSION_SQL)
    cursor.close.assert_called_once()
    assert session.rollback.call_count == 2
    session.close.assert_called_once()


@pytest.mark.parametrize(
    "index,value",
    [
        (0, "outro"),
        (1, "outro"),
        (2, "none"),
        (2, "simple"),
        (2, None),
        (3, "0"),
        (3, "16"),
        (3, None),
    ],
)
def test_simulated_session_requires_identity_tls_and_exact_request_limit(
    session, policy, index, value
):
    row = list(session.cursor.return_value.fetchone.return_value)
    row[index] = value
    session.cursor.return_value.fetchone.return_value = row
    extraction = MagicMock()
    with (
        pytest.raises(RuntimeError, match="Falha na validação"),
        database._verified_remote_session(session, policy),
    ):
        extraction()
    extraction.assert_not_called()
    session.rollback.assert_called_once()
    session.close.assert_called_once()


@pytest.mark.parametrize(
    "stage", ["consulta", "extração", "rollback", "fechamento", "consulta_e_fechamento"]
)
def test_simulated_session_errors_are_sanitized_and_attempt_cleanup(
    session, policy, capsys, stage
):
    sensitive_error = RuntimeError("PWD=sintetica;PRIVATE KEY=ficticia")
    if stage == "consulta_e_fechamento":
        session.close.side_effect = RuntimeError("diagnostico_fechamento")
    failing_call = {
        "consulta": session.cursor.return_value.execute,
        "extração": MagicMock(),
        "rollback": session.rollback,
        "fechamento": session.close,
        "consulta_e_fechamento": session.cursor.return_value.execute,
    }[stage]
    failing_call.side_effect = sensitive_error
    with (
        pytest.raises(RuntimeError) as error,
        database._verified_remote_session(session, policy),
    ):
        if stage == "extração":
            failing_call()
    output = capsys.readouterr()
    diagnostic = "".join(format_exception(error.value)) + output.out + output.err
    assert "sintetica" not in diagnostic
    assert "ficticia" not in diagnostic
    assert "diagnostico_fechamento" not in diagnostic
    assert error.value.__context__ is None
    assert error.value.__cause__ is None
    session.rollback.assert_called()
    session.close.assert_called_once()
