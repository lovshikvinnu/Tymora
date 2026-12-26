"""Typed, secret-free configuration for the standalone Windows enforcement agent."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path

DEFAULT_LOG_LEVEL = "INFO"
DEFAULT_LOG_MAX_BYTES = 5 * 1024 * 1024  # 5 MiB
DEFAULT_LOG_BACKUP_COUNT = 3
DEFAULT_MUTEX_NAME = r"Local\TymoraEnforcementAgent"
DEFAULT_SHUTDOWN_POLL_SECONDS = 0.25
ALLOWED_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})


class AgentConfigError(ValueError):
    """Raised when agent configuration values are missing or invalid."""


def resolve_default_data_dir() -> Path:
    """Resolve the canonical per-user data directory ``%LOCALAPPDATA%\\Tymora\\agent``."""
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if not local_app_data:
        raise AgentConfigError(
            "LOCALAPPDATA environment variable is not set; cannot resolve default agent data directory."
        )
    return Path(local_app_data) / "Tymora" / "agent"


@dataclass(frozen=True, slots=True)
class AgentConfig:
    """Immutable, secret-free runtime configuration for ``tymora_agent``."""

    data_dir: Path
    db_path: Path
    log_dir: Path
    log_level: str = DEFAULT_LOG_LEVEL
    log_max_bytes: int = DEFAULT_LOG_MAX_BYTES
    log_backup_count: int = DEFAULT_LOG_BACKUP_COUNT
    mutex_name: str = DEFAULT_MUTEX_NAME
    shutdown_poll_seconds: float = DEFAULT_SHUTDOWN_POLL_SECONDS

    def __post_init__(self) -> None:
        resolved_data = Path(self.data_dir).expanduser().resolve()
        resolved_db = Path(self.db_path).expanduser().resolve()
        resolved_log = Path(self.log_dir).expanduser().resolve()

        object.__setattr__(self, "data_dir", resolved_data)
        object.__setattr__(self, "db_path", resolved_db)
        object.__setattr__(self, "log_dir", resolved_log)

        if resolved_db.parent == resolved_log or resolved_db == resolved_log:
            raise AgentConfigError("log_dir must be separate from the database file location.")

        normalized_level = self.log_level.strip().upper() if isinstance(self.log_level, str) else ""
        if normalized_level not in ALLOWED_LOG_LEVELS:
            raise AgentConfigError(
                f"Invalid log_level {self.log_level!r}; expected one of {sorted(ALLOWED_LOG_LEVELS)}."
            )
        object.__setattr__(self, "log_level", normalized_level)

        if isinstance(self.log_max_bytes, bool) or not isinstance(self.log_max_bytes, int) or self.log_max_bytes < 1024:
            raise AgentConfigError("log_max_bytes must be an integer >= 1024.")
        if (
            isinstance(self.log_backup_count, bool)
            or not isinstance(self.log_backup_count, int)
            or self.log_backup_count < 1
        ):
            raise AgentConfigError("log_backup_count must be an integer >= 1.")

        if not isinstance(self.mutex_name, str) or not self.mutex_name.strip():
            raise AgentConfigError("mutex_name must be a non-empty string.")
        if any(ord(ch) < 32 for ch in self.mutex_name):
            raise AgentConfigError("mutex_name must not contain control characters.")
        if not self.mutex_name.startswith("Local\\"):
            raise AgentConfigError("mutex_name must be scoped to the current user session using 'Local\\'.")

        if (
            isinstance(self.shutdown_poll_seconds, bool)
            or not isinstance(self.shutdown_poll_seconds, (int, float))
            or self.shutdown_poll_seconds <= 0
        ):
            raise AgentConfigError("shutdown_poll_seconds must be a positive number.")

    @classmethod
    def from_data_dir(
        cls,
        data_dir: Path | str | None = None,
        *,
        log_level: str = DEFAULT_LOG_LEVEL,
        log_max_bytes: int = DEFAULT_LOG_MAX_BYTES,
        log_backup_count: int = DEFAULT_LOG_BACKUP_COUNT,
        mutex_name: str = DEFAULT_MUTEX_NAME,
        shutdown_poll_seconds: float = DEFAULT_SHUTDOWN_POLL_SECONDS,
    ) -> AgentConfig:
        """Build canonical configuration rooted at ``data_dir`` (or ``%LOCALAPPDATA%\\Tymora\\agent``)."""
        base_dir = Path(data_dir) if data_dir is not None else resolve_default_data_dir()
        return cls(
            data_dir=base_dir,
            db_path=base_dir / "agent.db",
            log_dir=base_dir / "logs",
            log_level=log_level,
            log_max_bytes=log_max_bytes,
            log_backup_count=log_backup_count,
            mutex_name=mutex_name,
            shutdown_poll_seconds=shutdown_poll_seconds,
        )
