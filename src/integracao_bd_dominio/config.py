import os
from dataclasses import dataclass


@dataclass(frozen=True)
class DatabaseConfig:
    server: str
    database: str
    driver: str

    def __post_init__(self):
        for field_name in ("server", "database", "driver"):
            value = getattr(self, field_name)

            if not isinstance(value, str) or not value.strip():
                raise ValueError(
                    f"O parâmetro '{field_name}' deve ser uma string não vazia."
                )

    @classmethod
    def from_env(cls) -> "DatabaseConfig":
        return cls(
            server=os.environ.get("IBD_DB_SERVER", ""),
            database=os.environ.get("IBD_DB_NAME", ""),
            driver=os.environ.get("IBD_DB_DRIVER", ""),
        )
