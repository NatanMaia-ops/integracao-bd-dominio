"""Política aprovada do perfil: deve vir de código protegido da implantação."""

import re
import ssl
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_ISLNK, S_ISREG

from integracao_bd_dominio.config import RemoteDatabaseConfig, _valid_host

_MAX_CERTIFICATE_BYTES = 64 * 1024
_PEM_CERTIFICATE = re.compile(
    rb"-----BEGIN CERTIFICATE-----\r?\n"
    rb"(?:[A-Za-z0-9+/=]+\r?\n)+-----END CERTIFICATE-----(?:\r?\n)?"
)


@dataclass(frozen=True)
class RemotePolicy:
    server: str
    database: str
    driver: str
    host: str
    port: int
    certificate_name: str
    trust_anchor: Path = field(repr=False)
    anchor_sha256: str = field(repr=False)
    login_seconds: int
    tcp_seconds: int
    first_reply_seconds: int
    request_seconds: int

    def __post_init__(self):
        if not isinstance(self.certificate_name, str) or not _valid_host(
            self.certificate_name
        ):
            raise ValueError("Nome de certificado TLS inválido.")
        path = self.trust_anchor
        if (
            not isinstance(path, Path)
            or not path.is_absolute()
            or (path.drive and re.fullmatch(r"[A-Za-z]:", path.drive) is None)
            or str(path).startswith(("//", "\\\\"))
            or ".." in path.parts
            or re.fullmatch(r"[A-Za-z0-9_ .:/\\-]+", str(path)) is None
            or any(":" in part or part.endswith((".", " ")) for part in path.parts[1:])
        ):
            raise ValueError("Caminho da âncora TLS inválido.")
        if (
            not isinstance(self.anchor_sha256, str)
            or re.fullmatch(r"[0-9a-f]{64}", self.anchor_sha256) is None
        ):
            raise ValueError("SHA-256 aprovado da âncora TLS inválido.")
        for value, maximum in (
            (self.login_seconds, 60),
            (self.tcp_seconds, 60),
            (self.first_reply_seconds, 60),
            (self.request_seconds, 300),
        ):
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError("Limite de tempo ODBC inválido.")
        if self.tcp_seconds + self.first_reply_seconds > self.login_seconds:
            raise ValueError("Limites de estabelecimento ODBC inconsistentes.")

    def verify(self, config: RemoteDatabaseConfig) -> None:
        database = config.database
        if (
            database.server,
            database.database,
            database.driver,
            database.host,
            config.port,
        ) != (self.server, self.database, self.driver, self.host, self.port):
            raise ValueError("Destino ODBC diverge da política protegida.")
        try:
            for entry in (*reversed(self.trust_anchor.parents), self.trust_anchor):
                metadata = entry.lstat()
                if S_ISLNK(metadata.st_mode) or (
                    getattr(metadata, "st_file_attributes", 0)
                    & FILE_ATTRIBUTE_REPARSE_POINT
                ):
                    raise ValueError
            if not S_ISREG(metadata.st_mode):
                raise ValueError
            with self.trust_anchor.open("rb") as anchor:
                contents = anchor.read(_MAX_CERTIFICATE_BYTES + 1)
            if (
                len(contents) > _MAX_CERTIFICATE_BYTES
                or sha256(contents).hexdigest() != self.anchor_sha256
                or _PEM_CERTIFICATE.fullmatch(contents) is None
            ):
                raise ValueError
            ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(
                cadata=contents.decode("ascii")
            )
        except (OSError, ValueError):
            pass
        else:
            return
        raise ValueError("Âncora TLS ausente, inválida ou diferente da aprovada.")


# A D77-A não distribui política de destino real nem habilita conexão.
APPROVED_REMOTE_POLICY: RemotePolicy | None = None
