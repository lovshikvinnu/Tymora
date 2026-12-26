"""Application configuration loaded from environment variables."""

from functools import lru_cache
from typing import Annotated, Literal
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_VALID_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
_ALLOWED_SQLITE_DRIVERS = {"sqlite", "sqlite+pysqlite"}
DEFAULT_MAX_ACTIVE_ENFORCEMENT_DEVICES = 5


def _parse_csv_list(value: str | list[str]) -> list[str]:
    if isinstance(value, str):
        items = [item.strip() for item in value.split(",") if item.strip()]
    else:
        items = [str(item).strip() for item in value if str(item).strip()]
    return items


class Settings(BaseSettings):
    """Typed environment configuration for the Tymora backend."""

    model_config = SettingsConfigDict(
        env_prefix="TYMORA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: Literal["development", "test", "production"] = "development"
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    database_url: str = "sqlite:///./data/tymora.db"
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        ]
    )
    allowed_hosts: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "127.0.0.1:8000",
            "localhost:8000",
            "127.0.0.1",
            "localhost",
        ]
    )
    log_level: str = "INFO"
    sqlite_busy_timeout_ms: int = Field(default=5000, ge=100, le=60000)
    allow_trusted_local_services: bool = False
    max_active_enforcement_devices: int = Field(
        default=DEFAULT_MAX_ACTIVE_ENFORCEMENT_DEVICES,
        ge=1,
    )

    # Stage 3.3 OS-protected key provisioning (D6). No general-purpose bypass flag.
    hmac_master_key_id: str | None = None
    hmac_master_key_file: str | None = None
    hmac_master_key_dpapi_file: str | None = None
    signing_key_id: str | None = None
    signing_private_key_file: str | None = None
    signing_private_key_dpapi_file: str | None = None
    signing_certificate_file: str | None = None
    root_public_key_file: str | None = None
    key_revocation_list_file: str | None = None

    @field_validator("host")
    @classmethod
    def validate_loopback_host(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in _LOOPBACK_HOSTS:
            raise ValueError(
                f"TYMORA_HOST must be a loopback address ({sorted(_LOOPBACK_HOSTS)}), got {value!r}."
            )
        return normalized

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("TYMORA_DATABASE_URL must not be empty.")
        try:
            parsed = make_url(cleaned)
        except (ArgumentError, ValueError) as exc:
            raise ValueError(
                f"TYMORA_DATABASE_URL is not a valid SQLAlchemy URL: {cleaned!r}."
            ) from exc

        if not parsed.drivername:
            raise ValueError("TYMORA_DATABASE_URL must specify a database driver.")
        if parsed.get_backend_name() != "sqlite":
            raise ValueError(
                f"TYMORA_DATABASE_URL must use SQLite in v0.1, got backend {parsed.get_backend_name()!r}."
            )
        if parsed.drivername.lower() not in _ALLOWED_SQLITE_DRIVERS:
            raise ValueError(
                f"TYMORA_DATABASE_URL must use a synchronous SQLite driver ({sorted(_ALLOWED_SQLITE_DRIVERS)}), got {parsed.drivername!r}."
            )
        if not parsed.database:
            raise ValueError(
                "TYMORA_DATABASE_URL for SQLite must include a database path or ':memory:'."
            )
        return cleaned

    @field_validator("cors_origins", mode="before")
    @classmethod
    def validate_cors_origins(cls, value: str | list[str]) -> list[str]:
        origins = _parse_csv_list(value)
        if not origins:
            raise ValueError("TYMORA_CORS_ORIGINS must contain at least one origin.")
        normalized: list[str] = []
        for origin in origins:
            if origin == "*":
                raise ValueError("Wildcard '*' is forbidden in TYMORA_CORS_ORIGINS.")
            parsed = urlparse(origin)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError(f"Invalid CORS origin: {origin!r}")
            normalized.append(f"{parsed.scheme}://{parsed.netloc}".lower())
        return normalized

    @field_validator("allowed_hosts", mode="before")
    @classmethod
    def validate_allowed_hosts(cls, value: str | list[str]) -> list[str]:
        hosts = [h.lower() for h in _parse_csv_list(value)]
        if not hosts:
            raise ValueError("TYMORA_ALLOWED_HOSTS must contain at least one host.")
        if "*" in hosts:
            raise ValueError("Wildcard '*' is forbidden in TYMORA_ALLOWED_HOSTS.")
        return hosts

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in _VALID_LOG_LEVELS:
            raise ValueError(
                f"TYMORA_LOG_LEVEL must be one of {sorted(_VALID_LOG_LEVELS)}, got {value!r}."
            )
        return normalized

    @field_validator("max_active_enforcement_devices", mode="before")
    @classmethod
    def validate_max_active_enforcement_devices(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError(
                "TYMORA_MAX_ACTIVE_ENFORCEMENT_DEVICES must be a positive integer."
            )
        if isinstance(value, int):
            if value < 1:
                raise ValueError(
                    "TYMORA_MAX_ACTIVE_ENFORCEMENT_DEVICES must be a positive integer."
                )
            return value
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped.isascii() or not stripped.isdigit():
                raise ValueError(
                    "TYMORA_MAX_ACTIVE_ENFORCEMENT_DEVICES must be a positive integer."
                )
            parsed = int(stripped)
            if parsed < 1:
                raise ValueError(
                    "TYMORA_MAX_ACTIVE_ENFORCEMENT_DEVICES must be a positive integer."
                )
            return parsed
        raise ValueError(
            "TYMORA_MAX_ACTIVE_ENFORCEMENT_DEVICES must be a positive integer."
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
