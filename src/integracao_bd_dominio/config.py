import os
import json
import re
from dataclasses import dataclass, field
from ipaddress import IPv4Address
from unicodedata import category

SQL_ANYWHERE_DRIVER = "SQL Anywhere 17"


def snapshot_v3_enabled():
    value = os.environ.get("IBD_ALLOW_SNAPSHOT_V3", "no")
    if value not in ("yes", "no"):
        raise ValueError("IBD_ALLOW_SNAPSHOT_V3 deve ser yes ou no")
    return value == "yes"


def validate_extraction_companies(value):
    """Escopo administrativo explícito; não reutiliza autorização web."""
    if (type(value) not in (list, tuple) or not value or len(value) > 1000
            or any(type(item) is not int or item < 0 for item in value)
            or len(set(value)) != len(value)):
        raise ValueError("Escopo de empresas para extração inválido")
    return tuple(value)


def parse_extraction_companies(raw):
    """Aceita lista JSON ('[1, 2]'), CSV ('1,2') ou código único ('1')."""
    if type(raw) in (list, tuple):
        return validate_extraction_companies(raw)
    if type(raw) is int:
        return validate_extraction_companies((raw,))
    if type(raw) is not str or not raw.strip():
        raise ValueError("Escopo de empresas para extração inválido")
    text = raw.strip()
    if text.startswith("["):
        try:
            return validate_extraction_companies(json.loads(text))
        except (ValueError, TypeError, RecursionError):
            raise ValueError("Escopo de empresas para extração inválido") from None
    parts = [part.strip() for part in text.split(",")]
    if any(not part.isascii() or not part.isdecimal() for part in parts):
        raise ValueError("Escopo de empresas para extração inválido")
    return validate_extraction_companies(tuple(int(part) for part in parts))


class AllCompaniesNotImplemented(ValueError):
    """A descoberta integral ainda não está disponível para execução."""


@dataclass(frozen=True)
class ExtractionScope:
    mode: str
    companies: tuple[int, ...] | None

    def __post_init__(self):
        if self.mode == "list":
            object.__setattr__(self, "companies", validate_extraction_companies(self.companies))
        elif self.mode != "all" or self.companies is not None:
            raise ValueError("Escopo de empresas para extração inválido")

    def require_executable_list(self):
        if self.mode == "all":
            raise AllCompaniesNotImplemented("Escopo all indisponível: descoberta de empresas ainda não implementada")
        return self.companies


def extraction_scope_from_env():
    """Ausência de modo mantém exclusivamente a lista legada, nunca descoberta."""
    mode = os.environ.get("IBD_EXTRACTION_SCOPE_MODE")
    raw = os.environ.get("IBD_EXTRACTION_COMPANIES")
    if mode == "all":
        if raw is not None:
            raise ValueError("Escopo all incompatível com lista de empresas configurada")
        return ExtractionScope("all", None)
    if mode not in (None, "list"):
        raise ValueError("Modo de escopo de extração inválido")
    try:
        return ExtractionScope("list", json.loads(raw if raw is not None else ""))
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Escopo de empresas para extração inválido") from None


def extraction_companies_from_env():
    """Retorna apenas escopo executável; o modo all continua bloqueado."""
    return extraction_scope_from_env().require_executable_list()


def executable_extraction_scope(companies):
    """Revalida uma lista explícita contra o modo administrativo, se definido."""
    configured = extraction_companies_from_env() if "IBD_EXTRACTION_SCOPE_MODE" in os.environ else None
    scope = validate_extraction_companies(companies)
    if configured is not None and set(configured) != set(scope):
        raise ValueError("Escopo configurado diverge do escopo informado")
    return scope


_DATABASE_NAME = re.compile(r"[A-Za-z0-9_.-]+(?: [A-Za-z0-9_.-]+)*")
_HOST_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOST_LAST_LABEL = r"[A-Za-z](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_DNS_HOST = re.compile(rf"(?:{_HOST_LABEL}\.)*{_HOST_LAST_LABEL}")


def _valid_host(host: str) -> bool:
    try:
        IPv4Address(host)
    except ValueError:
        return (
            len(host) <= 253
            and _DNS_HOST.fullmatch(host) is not None
            and re.fullmatch(r"0[xX][0-9A-Fa-f]+", host.rsplit(".", 1)[-1]) is None
        )
    return True


@dataclass(frozen=True)
class DatabaseConfig:
    server: str
    database: str
    driver: str
    user: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)
    host: str | None = None

    def __post_init__(self):
        for field_name in ("server", "database", "driver"):
            value = getattr(self, field_name)

            if not isinstance(value, str) or not value.strip():
                raise ValueError(
                    f"O parâmetro '{field_name}' deve ser uma string não vazia."
                )
        if (self.user is None) != (self.password is None):
            raise ValueError("Usuário e senha devem ser informados juntos.")
        for field_name in ("user", "password", "host"):
            value = getattr(self, field_name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(
                    f"O parâmetro '{field_name}' deve ser uma string não vazia."
                )

    def validate_connection_attributes(self) -> None:
        for field_name in ("server", "database"):
            if _DATABASE_NAME.fullmatch(getattr(self, field_name)) is None:
                raise ValueError(f"Identidade ODBC inválida: {field_name}.")
        if self.driver != SQL_ANYWHERE_DRIVER:
            raise ValueError("Driver ODBC não permitido.")
        if self.host is not None and not _valid_host(self.host):
            raise ValueError("Host ODBC inválido.")
        for value in (self.user, self.password):
            if value is not None and (
                value != value.strip()
                or any(
                    char in ";{}\"'" or category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
                    for char in value
                )
            ):
                # ODBC delimita com ponto e vírgula. O tratamento de delimitadores
                # literais e aspas pelo driver SAP ainda precisa de ensaio.
                raise ValueError("Credencial ODBC contém caracteres não suportados.")

    @classmethod
    def from_env(cls) -> "DatabaseConfig":
        return cls(
            server=os.environ.get("IBD_DB_SERVER", ""),
            database=os.environ.get("IBD_DB_NAME", ""),
            driver=os.environ.get("IBD_DB_DRIVER", ""),
            user=os.environ.get("IBD_DB_USER"),
            password=os.environ.get("IBD_DB_PASSWORD"),
            host=os.environ.get("IBD_DB_HOST"),
        )


@dataclass(frozen=True)
class RemoteDatabaseConfig:
    database: DatabaseConfig
    port: int

    def __post_init__(self):
        self.database.validate_connection_attributes()
        if self.database.host is None or self.database.user is None:
            raise ValueError("Host e credenciais ODBC explícitos são obrigatórios.")
        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("Porta ODBC inválida.")

    @classmethod
    def from_env(cls) -> "RemoteDatabaseConfig":
        database = DatabaseConfig.from_env()
        port = os.environ.get("IBD_DB_PORT", "")
        if re.fullmatch(r"[1-9][0-9]{0,4}", port) is None:
            raise ValueError("Porta ODBC explícita e válida é obrigatória.")
        remote = cls(database, int(port))
        approved = tuple(
            os.environ.get(f"IBD_APPROVED_DB_{field}")
            for field in ("SERVER", "NAME", "HOST", "PORT", "DRIVER")
        )
        if approved != (
            database.server,
            database.database,
            database.host,
            port,
            database.driver,
        ):
            raise ValueError("Origem ODBC não autorizada.")
        return remote
