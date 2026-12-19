"""Repository queries for IdempotencyRecord persistence and pruning."""

from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.time import ensure_utc
from app.models.wallet import IdempotencyRecord


def get_by_operation_and_key(
    session: Session,
    *,
    operation: str,
    idempotency_key: str,
) -> IdempotencyRecord | None:
    """Look up a cached idempotency record by (operation, idempotency_key)."""
    stmt = select(IdempotencyRecord).where(
        IdempotencyRecord.operation == operation,
        IdempotencyRecord.idempotency_key == idempotency_key,
    )
    return session.execute(stmt).scalars().one_or_none()


def create_record(session: Session, record: IdempotencyRecord) -> IdempotencyRecord:
    """Insert and flush an IdempotencyRecord inside the caller's active transaction."""
    session.add(record)
    session.flush()
    return record


def delete_expired_records(session: Session, *, now_utc: datetime) -> int:
    """Delete idempotency records whose retention window has expired (expires_at <= now_utc)."""
    cutoff = ensure_utc(now_utc)
    stmt = delete(IdempotencyRecord).where(IdempotencyRecord.expires_at <= cutoff)
    result = session.execute(stmt)
    return int(result.rowcount or 0)
