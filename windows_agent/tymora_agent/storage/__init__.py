"""Local SQLite WAL persistence and recovery foundation for ``tymora_agent``."""

from tymora_agent.storage.database import AgentDatabase, SQLITE_BUSY_TIMEOUT_MS, verify_sqlite_integrity
from tymora_agent.storage.errors import (
    AgentStorageError,
    CorruptDatabaseError,
    DatabaseIntegrityError,
    DuplicateLeaseReportError,
    ImmutableOutboxError,
    UnsupportedSchemaVersionError,
)
from tymora_agent.storage.migrations import CURRENT_SCHEMA_VERSION, apply_migrations, get_schema_version

__all__ = [
    "AgentDatabase",
    "AgentStorageError",
    "CURRENT_SCHEMA_VERSION",
    "CorruptDatabaseError",
    "DatabaseIntegrityError",
    "DuplicateLeaseReportError",
    "ImmutableOutboxError",
    "SQLITE_BUSY_TIMEOUT_MS",
    "UnsupportedSchemaVersionError",
    "apply_migrations",
    "get_schema_version",
    "verify_sqlite_integrity",
]
