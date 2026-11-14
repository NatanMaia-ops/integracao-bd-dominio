import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class DatabaseConfig:
    server: str
    database: str
    driver: str
    user: str | None = None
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
