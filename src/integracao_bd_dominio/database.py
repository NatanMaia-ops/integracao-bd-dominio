import os
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from typing import Any, NoReturn

from integracao_bd_dominio import odbc_policy
from integracao_bd_dominio.config import DatabaseConfig, RemoteDatabaseConfig
from integracao_bd_dominio.odbc_policy import RemotePolicy

_REMOTE_SESSION_SQL = (
    "SELECT PROPERTY('Name'), DB_PROPERTY('Name'), "
    "CONNECTION_PROPERTY('Encryption'), CONNECTION_PROPERTY('request_timeout')"
)


def _connection_attributes(config: DatabaseConfig) -> list[str]:
    if any(name.upper() == "SQLCONNECT" for name in os.environ):
        raise ValueError("Sobrescrita do perfil ODBC por SQLCONNECT não permitida.")
    config.validate_connection_attributes()
    attributes = [
        f"Driver={{{config.driver}}}",
        f"ServerName={config.server}",
        f"DatabaseName={config.database}",
    ]
    if config.user is not None:
        attributes.extend((f"UID={config.user}", f"PWD={config.password}"))
    return attributes


def build_connection_string(config: DatabaseConfig) -> str:
    """Serializa apenas o perfil local, sem descoberta nem autostart."""
    if config.host is not None:
        raise ValueError("O perfil SharedMemory não aceita host.")
    return ";".join(
        [*_connection_attributes(config), "LINKS=SharedMemory", "ASTART=NO"]
    )


def _remote_connection_parameters(
    config: RemoteDatabaseConfig, policy: RemotePolicy
) -> tuple[str, dict[str, int | bool]]:
    """Prepara a chamada ao driver para homologação; não estabelece conexão."""
    if any(
        name.upper().startswith(("IBD_DB_TLS", "IBD_APPROVED_DB_TLS"))
        for name in os.environ
    ):
        raise ValueError("Sobrescrita do perfil ODBC protegido não permitida.")
    attributes = _connection_attributes(config.database)
    policy.verify(config)
    transport = (
        f"LINKS=TCPIP(HOST={config.database.host};PORT={config.port};"
        f"DoBroadcast=NONE;VERIFY=YES;TO={policy.tcp_seconds})"
    )
    tls = (
        f"ENC=TLS(TRUSTED_CERTIFICATE={policy.trust_anchor};"
        f"CERTIFICATE_NAME={policy.certificate_name};MIN_TLS_VERSION=1.2)"
    )
    connection_string = ";".join(
        [
            *attributes,
            transport,
            "ASTART=NO",
            f"AppConnTimeout={policy.first_reply_seconds}",
            tls,
        ]
    )
    return connection_string, {"timeout": policy.login_seconds}


def open_remote_connection(
    config: RemoteDatabaseConfig,
    *,
    connect_fn: Callable[[str], Any] | None = None,
) -> AbstractContextManager[Any]:
    """Valida o perfil e mantém a barreira até a homologação conectada."""
    policy = odbc_policy.APPROVED_REMOTE_POLICY
    if policy is None:
        raise RuntimeError("Conexão ODBC remota bloqueada: política protegida ausente.")
    _remote_connection_parameters(config, policy)
    raise RuntimeError("Conexão ODBC remota bloqueada: homologação conectada pendente.")


def _verify_remote_session(connection: Any, policy: RemotePolicy) -> None:
    cursor = connection.cursor()
    try:
        cursor.execute(_REMOTE_SESSION_SQL)
        row = cursor.fetchone()
    finally:
        cursor.close()
    if row is None or len(row) != 4:
        raise RuntimeError("Propriedades da sessão ODBC indisponíveis.")
    server, database, encryption, request_timeout = row
    if server != policy.server or database != policy.database:
        raise RuntimeError("Identidade efetiva do destino ODBC divergente.")
    if not isinstance(encryption, str) or encryption.lower() not in {
        "rsa_tls",
        "rsa_tls_fips",
    }:
        raise RuntimeError("TLS da sessão ODBC não confirmado.")
    if type(request_timeout) not in (int, str) or str(request_timeout) != str(
        policy.request_seconds
    ):
        raise RuntimeError("Limite de requisição da sessão ODBC não confirmado.")


@contextmanager
def _verified_remote_session(
    connection: Any, policy: RemotePolicy
) -> Generator[Any, None, None]:
    """Verifica e encerra uma sessão já aberta. Exercitado somente com mocks."""
    operation_failed = True
    try:
        try:
            autocommit = connection.autocommit
            if type(autocommit) is not bool:
                raise RuntimeError("Comportamento de autocommit ODBC indeterminado.")
            try:
                _verify_remote_session(connection, policy)
            finally:
                if autocommit is False:
                    connection.rollback()
            try:
                yield connection
            finally:
                if autocommit is False:
                    connection.rollback()
        except Exception:  # noqa: BLE001, S110 - descarta o diagnóstico ODBC sensível
            pass
        else:
            operation_failed = False
            return
        _raise_clean_error("Falha na validação, leitura ou rollback da sessão ODBC.")
    finally:
        _close(connection, operation_failed=operation_failed)


def connect(config: DatabaseConfig, connect_fn: Callable[[str], Any] | None = None):
    """Abre apenas o perfil SharedMemory com diagnóstico público controlado."""
    connection_string = build_connection_string(config)
    try:
        if connect_fn is None:
            import pyodbc

            connect_fn = pyodbc.connect
        return connect_fn(connection_string)
    except Exception:  # noqa: BLE001, S110 - descarta o diagnóstico ODBC sensível
        pass
    _raise_clean_error("Falha na abertura da conexão ODBC.")


@contextmanager
def open_connection(
    config: DatabaseConfig,
    connect_fn=None,
) -> Generator[Any, None, None]:
    connection = connect(config, connect_fn=connect_fn)

    operation_failed = True
    try:
        yield connection
        operation_failed = False
    finally:
        _close(connection, operation_failed=operation_failed)


def _close(connection: Any, *, operation_failed: bool) -> None:
    try:
        connection.close()
    except Exception:  # noqa: BLE001, S110 - descarta o diagnóstico ODBC sensível
        pass
    else:
        return
    if operation_failed:
        _raise_clean_error("Falha na operação e no fechamento da conexão ODBC.")
    _raise_clean_error("Falha no fechamento da conexão ODBC.")


def _raise_clean_error(message: str) -> NoReturn:
    try:
        raise RuntimeError(message) from None
    except RuntimeError as error:
        # O erro ativo do chamador pode voltar como __context__ durante o close.
        error.__context__ = None
        raise
