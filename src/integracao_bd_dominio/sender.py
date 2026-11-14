"""Comando diário do Windows; nenhuma conexão é aberta ao importar este módulo."""

import os
from dataclasses import dataclass
from pathlib import Path

from integracao_bd_dominio.config import DatabaseConfig
from integracao_bd_dominio.consistent import extract_consistently
from integracao_bd_dominio.database import open_connection
from integracao_bd_dominio.extractor import extract_snapshot
from integracao_bd_dominio.sync import (
    SFTPTransport,
    _private_directory,
    run_daily_sender,
)


def _required(name):
    value = os.environ.get(name, "")
    if not value.strip():
        raise ValueError(f"Configuração obrigatória ausente: {name}")
    return value


@dataclass(frozen=True)
class SenderSettings:
    database: DatabaseConfig
    output_directory: Path
    sftp_host: str
    sftp_user: str
    sftp_port: int
    key_file: Path
    known_hosts: Path
    remote_directory: str

    @classmethod
    def from_env(cls):
        if _required("IBD_DB_READ_ONLY_VERIFIED") != "yes":
            raise ValueError("Conta de leitura ainda não verificada")
        if _required("IBD_DB_SNAPSHOT_ISOLATION_VERIFIED") != "yes":
            raise ValueError("Isolamento snapshot ainda não verificado")
        database = DatabaseConfig.from_env()
        if database.user is None or database.password is None or database.host is None:
            raise ValueError("Credenciais e host ODBC explícitos são obrigatórios")
        approved_database = (
            _required("IBD_APPROVED_DB_SERVER"),
            _required("IBD_APPROVED_DB_NAME"),
            _required("IBD_APPROVED_DB_HOST"),
        )
        if (database.server, database.database, database.host) != approved_database:
            raise ValueError("Origem ODBC não autorizada")
        host = _required("IBD_SFTP_HOST")
        user = _required("IBD_SFTP_USER")
        remote = _required("IBD_SFTP_REMOTE_DIRECTORY")
        if (
            host != _required("IBD_APPROVED_SFTP_HOST")
            or user != _required("IBD_APPROVED_SFTP_USER")
            or remote != _required("IBD_APPROVED_REMOTE_DIRECTORY")
        ):
            raise ValueError("Destino SFTP não autorizado")
        try:
            port = int(_required("IBD_SFTP_PORT"))
        except ValueError as error:
            raise ValueError("Porta SFTP inválida") from error
        if not 1 <= port <= 65535:
            raise ValueError("Porta SFTP inválida")
        output = _private_directory(_required("IBD_SNAPSHOT_OUTPUT_DIR"))
        return cls(
            database=database,
            output_directory=output,
            sftp_host=host,
            sftp_user=user,
            sftp_port=port,
            key_file=Path(_required("IBD_SFTP_KEY_FILE")),
            known_hosts=Path(_required("IBD_SFTP_KNOWN_HOSTS")),
            remote_directory=remote,
        )


def run_sender(
    settings: SenderSettings, *, connect_fn=None, transport=None, extract_fn=None
):
    """Permite testes com conector e transporte injetados."""
    if transport is None:
        transport = SFTPTransport(
            host=settings.sftp_host,
            user=settings.sftp_user,
            port=settings.sftp_port,
            key_file=settings.key_file,
            known_hosts=settings.known_hosts,
            remote_directory=settings.remote_directory,
        )
    return run_daily_sender(
        lambda: open_connection(settings.database, connect_fn=connect_fn),
        transport,
        settings.output_directory,
        extract=lambda connection: extract_consistently(
            connection, extract=extract_fn or extract_snapshot
        ),
    )


def main():
    try:
        settings = SenderSettings.from_env()
        path = run_sender(settings)
    except Exception:  # noqa: BLE001 - exceções ODBC podem conter segredos
        raise SystemExit(
            "Envio não concluído; verifique o status privado e a configuração."
        ) from None
    print("Carga de hoje já enviada." if path is None else "Snapshot enviado.")


if __name__ == "__main__":
    main()
