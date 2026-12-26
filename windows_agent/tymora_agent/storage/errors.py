"""Local SQLite persistence and recovery foundation errors (Slice G)."""

from __future__ import annotations


class AgentStorageError(RuntimeError):
    """Base error for local agent storage failures."""


class CorruptDatabaseError(AgentStorageError):
    """Raised when the local agent database fails corruption/header checks (file preserved)."""


class UnsupportedSchemaVersionError(AgentStorageError):
    """Raised when ``PRAGMA user_version`` is newer than this agent build supports."""


class DatabaseIntegrityError(AgentStorageError):
    """Raised when SQLite integrity or foreign-key checks fail."""


class ImmutableOutboxError(AgentStorageError):
    """Raised when code or SQL attempts to mutate/delete immutable outbox identity or payload."""


class DuplicateLeaseReportError(AgentStorageError):
    """Raised when attempting to enqueue a second report for a lease or reuse an idempotency key."""
