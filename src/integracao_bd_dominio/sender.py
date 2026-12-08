"""Comando diário do Windows; nenhuma conexão é aberta ao importar este módulo."""

import os
from dataclasses import dataclass
from contextlib import nullcontext
from datetime import date
from pathlib import Path

from integracao_bd_dominio.config import RemoteDatabaseConfig, executable_extraction_scope, extraction_companies_from_env
from integracao_bd_dominio.consistent import extract_double_read
from integracao_bd_dominio.database import open_remote_connection
from integracao_bd_dominio.extractor import extract_snapshot
from integracao_bd_dominio.report_rules import validate_full_aso_mode
from integracao_bd_dominio.snapshots import read_snapshot_file, validate_snapshot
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
    database: RemoteDatabaseConfig
    output_directory: Path
    sftp_host: str
    sftp_user: str
    sftp_port: int
    key_file: Path
    known_hosts: Path
    remote_directory: str
    snapshot_version: int = 1
    approved_companies: tuple[int, ...] = ()
    v2_operation_verified: bool = False
    v3_operation_verified: bool = False
    fonte_aso: str | None = None

    @classmethod
    def from_env(cls):
        validate_full_aso_mode(os.environ.get("IBD_ASO_FULL_OPERATIONAL"))
        approved_companies = extraction_companies_from_env()
        raw_version = os.environ.get("IBD_SNAPSHOT_VERSION", "1")
        if raw_version not in ("1", "2", "3"):
            raise ValueError("Versão de snapshot inválida")
        v2_verified = os.environ.get("IBD_SNAPSHOT_V2_VERIFIED") == "yes"
        if raw_version == "2" and not v2_verified:
            raise ValueError("Uso operacional de snapshot v2 não verificado")
        v3_verified = os.environ.get("IBD_SNAPSHOT_V3_VERIFIED") == "yes"
        source = os.environ.get("IBD_ASO_SOURCE")
        if raw_version == "3" and (not v3_verified or source not in ("monitoramento_saude", "atestados_ocupacionais")):
            raise ValueError("Uso operacional de snapshot v3 ou fonte não autorizados")
        if raw_version != "3" and source is not None:
            raise ValueError("Fonte de ASO incompatível")
        if _required("IBD_DB_READ_ONLY_VERIFIED") != "yes":
            raise ValueError("Conta de leitura ainda não verificada")
        if _required("IBD_DB_SNAPSHOT_ISOLATION_VERIFIED") != "yes":
            raise ValueError("Isolamento snapshot ainda não verificado")
        database = RemoteDatabaseConfig.from_env()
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
            snapshot_version=int(raw_version),
            approved_companies=approved_companies,
            v2_operation_verified=v2_verified,
            v3_operation_verified=v3_verified,
            fonte_aso=source,
        )


def run_sender(
    settings: SenderSettings, *, connect_fn=None, transport=None, extract_fn=None,
    reference_date=None,
):
    """Permite testes com conector e transporte injetados."""
    validate_full_aso_mode(os.environ.get("IBD_ASO_FULL_OPERATIONAL"))
    if reference_date is not None and type(reference_date) is not date:
        raise ValueError("Data de referência inválida")
    scope = executable_extraction_scope(settings.approved_companies)
    if type(settings.snapshot_version) is not int or settings.snapshot_version not in (1, 2, 3):
        raise ValueError("Versão de snapshot inválida")
    if settings.snapshot_version == 2 and settings.v2_operation_verified is not True:
        raise ValueError("Uso operacional de snapshot v2 não verificado")
    if settings.snapshot_version == 3 and (settings.v3_operation_verified is not True or settings.fonte_aso not in ('monitoramento_saude', 'atestados_ocupacionais') or type(reference_date) is not date):
        raise ValueError("Uso de v3 exige autorização, fonte e data de referência")
    if settings.snapshot_version != 3 and settings.fonte_aso is not None:
        raise ValueError("Fonte de ASO incompatível")
    if extract_fn is None:
        extract_fn = lambda connection: extract_snapshot(
            connection, reference_date=reference_date or date.today(),
            snapshot_version=settings.snapshot_version, approved_companies=scope,
            **({'fonte_aso': settings.fonte_aso} if settings.snapshot_version == 3 else {}),
        )
    def check_scope(snapshot):
        validate_snapshot(snapshot, allow_v3=settings.snapshot_version == 3)
        if snapshot['version'] == 3 and snapshot['fonte_aso'] != settings.fonte_aso:
            raise ValueError("Fonte de ASO divergente")
        if {row["codi_emp"] for row in snapshot["companies"]} != set(scope):
            raise ValueError("Snapshot incompatível com escopo aprovado")
    open_remote_connection(settings.database, connect_fn=connect_fn)
    if transport is None:
        transport = SFTPTransport(
            host=settings.sftp_host,
            user=settings.sftp_user,
            port=settings.sftp_port,
            key_file=settings.key_file,
            known_hosts=settings.known_hosts,
            remote_directory=settings.remote_directory,
            allow_v3=settings.snapshot_version == 3,
        )
    return run_daily_sender(
        nullcontext,
        transport,
        settings.output_directory,
        extract=lambda _connection: extract_double_read(
            lambda: open_remote_connection(settings.database, connect_fn=connect_fn),
            extract=extract_fn,
            allow_v3=settings.snapshot_version == 3,
            context_managed=True,
        ),
        expected_snapshot_version=settings.snapshot_version,
        snapshot_guard=check_scope,
        allow_v3=settings.snapshot_version == 3,
        **({'read_pending': lambda path: read_snapshot_file(path, allow_v3=True)} if settings.snapshot_version == 3 else {}),
    )


def main():
    try:
        settings = SenderSettings.from_env()
        reference_date = None
        if settings.snapshot_version == 3:
            raw_date = _required('IBD_REFERENCE_DATE')
            reference_date = date.fromisoformat(raw_date)
            if reference_date.isoformat() != raw_date:
                raise ValueError('Data de referência inválida')
        path = run_sender(settings, reference_date=reference_date)
    except Exception:  # noqa: BLE001 - exceções ODBC podem conter segredos
        raise SystemExit(
            "Envio não concluído; verifique o status privado e a configuração."
        ) from None
    print("Carga de hoje já enviada." if path is None else "Snapshot publicado; importação não confirmada.")
    print("Envio técnico; operação integral de ASO não homologada.")


if __name__ == "__main__":
    main()
