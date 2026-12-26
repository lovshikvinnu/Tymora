"""SQLAlchemy repository for temporary target exclusions and append-only audits (Stage 3.4 PR E).

All functions flush only; transaction boundaries (BEGIN IMMEDIATE) are owned by services.
Audit rows are strictly append-only (no update or delete helpers exist).
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.enforcement import TargetExclusionAudit, TargetTemporaryExclusion

NON_TERMINAL_EXCLUSION_STATUSES = (
    "pending_activation",
    "active",
    "pending_restoration",
)
EFFECTIVE_EXCLUDED_STATUSES = (
    "active",
    "pending_restoration",
)


def create_exclusion(
    session: Session, exclusion: TargetTemporaryExclusion
) -> TargetTemporaryExclusion:
    session.add(exclusion)
    session.flush()
    return exclusion


def get_exclusion_by_id(
    session: Session, exclusion_id: UUID
) -> TargetTemporaryExclusion | None:
    return session.execute(
        select(TargetTemporaryExclusion).where(TargetTemporaryExclusion.id == exclusion_id)
    ).scalar_one_or_none()


def get_non_terminal_exclusion_for_target(
    session: Session, device_id: UUID, target_id: UUID
) -> TargetTemporaryExclusion | None:
    stmt = select(TargetTemporaryExclusion).where(
        TargetTemporaryExclusion.device_id == device_id,
        TargetTemporaryExclusion.target_id == target_id,
        TargetTemporaryExclusion.status.in_(NON_TERMINAL_EXCLUSION_STATUSES),
    )
    return session.execute(stmt).scalar_one_or_none()


def list_exclusions_for_device(
    session: Session,
    device_id: UUID,
    *,
    include_terminal: bool = True,
) -> list[TargetTemporaryExclusion]:
    stmt = select(TargetTemporaryExclusion).where(
        TargetTemporaryExclusion.device_id == device_id
    )
    if not include_terminal:
        stmt = stmt.where(
            TargetTemporaryExclusion.status.in_(NON_TERMINAL_EXCLUSION_STATUSES)
        )
    stmt = stmt.order_by(
        TargetTemporaryExclusion.requested_at.desc(),
        TargetTemporaryExclusion.id.desc(),
    )
    return list(session.execute(stmt).scalars().all())


def list_non_terminal_exclusions_for_device(
    session: Session, device_id: UUID
) -> list[TargetTemporaryExclusion]:
    stmt = (
        select(TargetTemporaryExclusion)
        .where(
            TargetTemporaryExclusion.device_id == device_id,
            TargetTemporaryExclusion.status.in_(NON_TERMINAL_EXCLUSION_STATUSES),
        )
        .order_by(
            TargetTemporaryExclusion.requested_at.asc(),
            TargetTemporaryExclusion.id.asc(),
        )
    )
    return list(session.execute(stmt).scalars().all())


def list_effectively_excluded_target_ids(
    session: Session, device_id: UUID
) -> set[UUID]:
    stmt = select(TargetTemporaryExclusion.target_id).where(
        TargetTemporaryExclusion.device_id == device_id,
        TargetTemporaryExclusion.status.in_(EFFECTIVE_EXCLUDED_STATUSES),
    )
    return set(session.execute(stmt).scalars().all())


def create_audit(
    session: Session, audit: TargetExclusionAudit
) -> TargetExclusionAudit:
    """Append an immutable exclusion lifecycle audit event."""
    session.add(audit)
    session.flush()
    return audit


def list_audits_for_device(
    session: Session, device_id: UUID
) -> list[TargetExclusionAudit]:
    stmt = (
        select(TargetExclusionAudit)
        .where(TargetExclusionAudit.device_id == device_id)
        .order_by(TargetExclusionAudit.occurred_at.asc(), TargetExclusionAudit.id.asc())
    )
    return list(session.execute(stmt).scalars().all())


def list_audits_for_exclusion(
    session: Session, exclusion_id: UUID
) -> list[TargetExclusionAudit]:
    stmt = (
        select(TargetExclusionAudit)
        .where(TargetExclusionAudit.exclusion_id == exclusion_id)
        .order_by(TargetExclusionAudit.occurred_at.asc(), TargetExclusionAudit.id.asc())
    )
    return list(session.execute(stmt).scalars().all())


def get_first_audit_by_operation_and_idempotency_key(
    session: Session,
    *,
    operation: str,
    idempotency_key: str,
) -> TargetExclusionAudit | None:
    """Lookup an audit event scoped to (operation, idempotency_key) for post-cache-expiry checks."""
    stmt = (
        select(TargetExclusionAudit)
        .where(
            TargetExclusionAudit.operation == operation,
            TargetExclusionAudit.idempotency_key == idempotency_key,
        )
        .order_by(TargetExclusionAudit.occurred_at.asc(), TargetExclusionAudit.id.asc())
        .limit(1)
    )
    return session.execute(stmt).scalar_one_or_none()
