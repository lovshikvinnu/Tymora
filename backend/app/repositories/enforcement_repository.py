"""SQLAlchemy repository for Stage 3.3 enrollment, devices, audits, and nonces.

All functions flush only; transaction boundaries (BEGIN IMMEDIATE) are owned by services.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models.enforcement import (
    DeviceCredentialAudit,
    DeviceManagementAudit,
    DeviceRequestNonce,
    EnforcementDevice,
    EnforcementEnrollmentToken,
    EnforcementTarget,
    EnforcementTargetSnapshot,
    LeaseRecoveryAudit,
)


def create_enrollment_token(session: Session, token: EnforcementEnrollmentToken) -> EnforcementEnrollmentToken:
    session.add(token)
    session.flush()
    return token


def get_enrollment_token_by_id(session: Session, token_id: UUID) -> EnforcementEnrollmentToken | None:
    return session.execute(
        select(EnforcementEnrollmentToken).where(EnforcementEnrollmentToken.id == token_id)
    ).scalar_one_or_none()


def get_enrollment_token_by_verifier(
    session: Session, token_verifier: str
) -> EnforcementEnrollmentToken | None:
    return session.execute(
        select(EnforcementEnrollmentToken).where(
            EnforcementEnrollmentToken.token_verifier == token_verifier
        )
    ).scalar_one_or_none()


def create_device(session: Session, device: EnforcementDevice) -> EnforcementDevice:
    session.add(device)
    session.flush()
    return device


def get_device_by_id(session: Session, device_id: UUID) -> EnforcementDevice | None:
    return session.execute(
        select(EnforcementDevice).where(EnforcementDevice.id == device_id)
    ).scalar_one_or_none()


def count_active_devices(session: Session) -> int:
    """Return the number of enforcement devices with status='active'."""
    stmt = select(func.count(EnforcementDevice.id)).where(
        EnforcementDevice.status == "active"
    )
    return int(session.execute(stmt).scalar_one())


def list_devices(session: Session) -> list[EnforcementDevice]:
    """Return all devices ordered deterministically by created_at DESC, id DESC."""
    stmt = select(EnforcementDevice).order_by(
        EnforcementDevice.created_at.desc(),
        EnforcementDevice.id.desc(),
    )
    return list(session.execute(stmt).scalars().all())


def create_credential_audit(session: Session, audit: DeviceCredentialAudit) -> DeviceCredentialAudit:
    session.add(audit)
    session.flush()
    return audit


def create_management_audit(
    session: Session, audit: DeviceManagementAudit
) -> DeviceManagementAudit:
    """Append a non-credential device management audit record (append-only)."""
    session.add(audit)
    session.flush()
    return audit


def list_management_audits_for_device(
    session: Session, device_id: UUID
) -> list[DeviceManagementAudit]:
    """Return device management audit rows ordered deterministically by created_at ASC, id ASC."""
    stmt = (
        select(DeviceManagementAudit)
        .where(DeviceManagementAudit.device_id == device_id)
        .order_by(DeviceManagementAudit.created_at.asc(), DeviceManagementAudit.id.asc())
    )
    return list(session.execute(stmt).scalars().all())


def insert_request_nonce(session: Session, nonce_row: DeviceRequestNonce) -> DeviceRequestNonce:
    session.add(nonce_row)
    session.flush()
    return nonce_row


def prune_expired_nonces(session: Session, *, now_utc: datetime) -> int:
    """Delete only nonces whose 10-minute retention window has strictly elapsed."""
    result = session.execute(
        delete(DeviceRequestNonce).where(DeviceRequestNonce.expires_at <= now_utc)
    )
    return int(result.rowcount or 0)


def list_targets_for_device(session: Session, device_id: UUID) -> list[EnforcementTarget]:
    """Return all configured targets for a device ordered deterministically by target_key ASC."""
    stmt = (
        select(EnforcementTarget)
        .where(EnforcementTarget.device_id == device_id)
        .order_by(EnforcementTarget.target_key.asc(), EnforcementTarget.id.asc())
    )
    return list(session.execute(stmt).scalars().all())


def get_targets_by_ids(session: Session, target_ids: list[UUID]) -> list[EnforcementTarget]:
    """Return enforcement targets matching the supplied IDs."""
    if not target_ids:
        return []
    stmt = select(EnforcementTarget).where(EnforcementTarget.id.in_(target_ids))
    return list(session.execute(stmt).scalars().all())


def create_target(session: Session, target: EnforcementTarget) -> EnforcementTarget:
    session.add(target)
    session.flush()
    return target


def delete_target(session: Session, target: EnforcementTarget) -> None:
    session.delete(target)
    session.flush()


def create_target_snapshot(
    session: Session, snapshot: EnforcementTargetSnapshot
) -> EnforcementTargetSnapshot:
    session.add(snapshot)
    session.flush()
    return snapshot


def list_target_snapshots_for_device(
    session: Session, device_id: UUID
) -> list[EnforcementTargetSnapshot]:
    stmt = (
        select(EnforcementTargetSnapshot)
        .where(EnforcementTargetSnapshot.device_id == device_id)
        .order_by(EnforcementTargetSnapshot.version.asc())
    )
    return list(session.execute(stmt).scalars().all())


def get_target_snapshot_by_id(
    session: Session, snapshot_id: UUID
) -> EnforcementTargetSnapshot | None:
    return session.get(EnforcementTargetSnapshot, snapshot_id)


def get_target_snapshot_by_device_and_version(
    session: Session, device_id: UUID, version: int
) -> EnforcementTargetSnapshot | None:
    stmt = select(EnforcementTargetSnapshot).where(
        EnforcementTargetSnapshot.device_id == device_id,
        EnforcementTargetSnapshot.version == version,
    )
    return session.execute(stmt).scalars().one_or_none()


def create_recovery_audit(
    session: Session, audit: LeaseRecoveryAudit
) -> LeaseRecoveryAudit:
    session.add(audit)
    session.flush()
    return audit


def get_recovery_audit_by_lease_id(
    session: Session, lease_id: UUID
) -> LeaseRecoveryAudit | None:
    stmt = select(LeaseRecoveryAudit).where(LeaseRecoveryAudit.lease_id == lease_id)
    return session.execute(stmt).scalars().one_or_none()


def get_recovery_audit_by_idempotency_key(
    session: Session, idempotency_key: str
) -> LeaseRecoveryAudit | None:
    stmt = select(LeaseRecoveryAudit).where(
        LeaseRecoveryAudit.idempotency_key == idempotency_key
    )
    return session.execute(stmt).scalars().one_or_none()
