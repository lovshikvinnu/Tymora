"""Repository queries for wallet transactions, credit lots, reservations, and allocations."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.time import ensure_utc
from app.models.entertainment import (
    EntertainmentLeaseReport,
    EntertainmentSession,
    EntertainmentSessionLease,
)
from app.models.focus import FocusSession
from app.models.wallet import (
    CreditLot,
    CreditLotReservation,
    WalletAllocation,
    WalletTransaction,
)


def get_focus_session_by_id(session: Session, focus_session_id: UUID) -> FocusSession | None:
    """Return a FocusSession row by primary key if it exists."""
    return session.get(FocusSession, focus_session_id)


def get_entertainment_session_by_id(
    session: Session, entertainment_session_id: UUID
) -> EntertainmentSession | None:
    """Return an EntertainmentSession row by primary key if it exists."""
    return session.get(EntertainmentSession, entertainment_session_id)


def create_transaction(session: Session, tx: WalletTransaction) -> WalletTransaction:
    """Insert and flush a WalletTransaction inside the caller's active transaction."""
    session.add(tx)
    session.flush()
    return tx


def get_transaction_by_focus_session(
    session: Session, focus_session_id: UUID
) -> WalletTransaction | None:
    """Look up the earning WalletTransaction linked to a focus session."""
    stmt = select(WalletTransaction).where(
        WalletTransaction.focus_session_id == focus_session_id
    )
    return session.execute(stmt).scalars().one_or_none()


def get_transaction_by_entertainment_lease(
    session: Session, entertainment_lease_id: UUID
) -> WalletTransaction | None:
    """Look up the spend WalletTransaction linked to an entertainment lease."""
    stmt = select(WalletTransaction).where(
        WalletTransaction.entertainment_lease_id == entertainment_lease_id
    )
    return session.execute(stmt).scalars().one_or_none()


def get_transaction_by_type_and_idempotency_key(
    session: Session,
    *,
    transaction_type: str,
    idempotency_key: str,
) -> WalletTransaction | None:
    """Look up a WalletTransaction by (transaction_type, idempotency_key)."""
    stmt = select(WalletTransaction).where(
        WalletTransaction.transaction_type == transaction_type,
        WalletTransaction.idempotency_key == idempotency_key,
    )
    return session.execute(stmt).scalars().one_or_none()


def list_transactions(
    session: Session,
    *,
    transaction_type: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> list[WalletTransaction]:
    """List wallet transactions ordered deterministically by created_at DESC, id DESC."""
    stmt = select(WalletTransaction)
    if transaction_type is not None:
        stmt = stmt.where(WalletTransaction.transaction_type == transaction_type)
    stmt = (
        stmt.order_by(WalletTransaction.created_at.desc(), WalletTransaction.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(session.execute(stmt).scalars().all())


def count_transactions(
    session: Session,
    *,
    transaction_type: str | None = None,
) -> int:
    """Count wallet transactions matching the optional transaction_type filter."""
    stmt = select(func.count()).select_from(WalletTransaction)
    if transaction_type is not None:
        stmt = stmt.where(WalletTransaction.transaction_type == transaction_type)
    return int(session.execute(stmt).scalar_one())


def sum_ledger_balance(session: Session) -> int:
    """Return the exact integer sum of all wallet_transactions.amount_seconds."""
    stmt = select(func.coalesce(func.sum(WalletTransaction.amount_seconds), 0))
    return int(session.execute(stmt).scalar_one())


def create_credit_lot(session: Session, lot: CreditLot) -> CreditLot:
    """Insert and flush a CreditLot inside the caller's active transaction."""
    session.add(lot)
    session.flush()
    return lot


def get_credit_lot_by_earn_transaction(
    session: Session, earn_transaction_id: UUID
) -> CreditLot | None:
    """Look up the CreditLot associated with an earning transaction."""
    stmt = select(CreditLot).where(CreditLot.earn_transaction_id == earn_transaction_id)
    return session.execute(stmt).scalars().one_or_none()


def list_overdue_active_lots(session: Session, *, now_utc: datetime) -> list[CreditLot]:
    """Return active lots with expires_at <= now_utc ordered deterministically."""
    cutoff = ensure_utc(now_utc)
    stmt = (
        select(CreditLot)
        .where(
            CreditLot.status == "active",
            CreditLot.expires_at <= cutoff,
        )
        .order_by(CreditLot.expires_at.asc(), CreditLot.created_at.asc(), CreditLot.id.asc())
    )
    return list(session.execute(stmt).scalars().all())


def list_overdue_unreserved_active_lots(
    session: Session, *, now_utc: datetime
) -> list[CreditLot]:
    """Return overdue active lots that hold zero active reservations."""
    cutoff = ensure_utc(now_utc)
    reserved_lot_ids = select(CreditLotReservation.credit_lot_id).where(
        CreditLotReservation.status == "active"
    )
    stmt = (
        select(CreditLot)
        .where(
            CreditLot.status == "active",
            CreditLot.expires_at <= cutoff,
            ~CreditLot.id.in_(reserved_lot_ids),
        )
        .order_by(CreditLot.expires_at.asc(), CreditLot.created_at.asc(), CreditLot.id.asc())
    )
    return list(session.execute(stmt).scalars().all())


def list_available_active_lots(session: Session, *, now_utc: datetime) -> list[CreditLot]:
    """Return unexpired active lots ordered by expires_at ASC, created_at ASC, id ASC."""
    cutoff = ensure_utc(now_utc)
    stmt = (
        select(CreditLot)
        .where(
            CreditLot.status == "active",
            CreditLot.expires_at > cutoff,
            CreditLot.remaining_seconds > 0,
        )
        .order_by(CreditLot.expires_at.asc(), CreditLot.created_at.asc(), CreditLot.id.asc())
    )
    return list(session.execute(stmt).scalars().all())


def list_active_lots(session: Session) -> list[CreditLot]:
    """Return all CreditLot rows with status == 'active' ordered deterministically."""
    stmt = (
        select(CreditLot)
        .where(CreditLot.status == "active")
        .order_by(CreditLot.expires_at.asc(), CreditLot.created_at.asc(), CreditLot.id.asc())
    )
    return list(session.execute(stmt).scalars().all())


def sum_active_reserved_by_lot(
    session: Session, *, lot_ids: list[UUID] | None = None
) -> dict[UUID, int]:
    """Return mapping of credit_lot_id -> active reserved_seconds."""
    if lot_ids is not None and len(lot_ids) == 0:
        return {}
    stmt = (
        select(
            CreditLotReservation.credit_lot_id,
            func.coalesce(func.sum(CreditLotReservation.reserved_seconds), 0),
        )
        .where(CreditLotReservation.status == "active")
        .group_by(CreditLotReservation.credit_lot_id)
    )
    if lot_ids is not None:
        stmt = stmt.where(CreditLotReservation.credit_lot_id.in_(lot_ids))
    return {lot_id: int(total) for lot_id, total in session.execute(stmt).all()}


def sum_total_active_reserved_seconds(session: Session) -> int:
    """Return total active reserved seconds across all lots (including overdue)."""
    stmt = select(func.coalesce(func.sum(CreditLotReservation.reserved_seconds), 0)).where(
        CreditLotReservation.status == "active"
    )
    return int(session.execute(stmt).scalar_one())


def sum_available_balance(session: Session, *, now_utc: datetime) -> int:
    """Return spendable unreserved seconds across active, unexpired, positive-balance lots."""
    lots = list_available_active_lots(session, now_utc=now_utc)
    if not lots:
        return 0
    reserved_map = sum_active_reserved_by_lot(session, lot_ids=[lot.id for lot in lots])
    return sum(lot.remaining_seconds - reserved_map.get(lot.id, 0) for lot in lots)


def sum_overdue_unreserved_seconds(session: Session, *, now_utc: datetime) -> int:
    """Return unreserved overdue remaining seconds awaiting expiry materialization."""
    overdue_lots = list_overdue_active_lots(session, now_utc=now_utc)
    if not overdue_lots:
        return 0
    reserved_map = sum_active_reserved_by_lot(
        session, lot_ids=[lot.id for lot in overdue_lots]
    )
    return sum(lot.remaining_seconds - reserved_map.get(lot.id, 0) for lot in overdue_lots)


def sum_all_lot_remaining_seconds(session: Session) -> int:
    """Return the sum of remaining_seconds across all credit lots for reconciliation and cap."""
    stmt = select(func.coalesce(func.sum(CreditLot.remaining_seconds), 0))
    return int(session.execute(stmt).scalar_one())


def mark_lot_expired(session: Session, lot: CreditLot, *, updated_at: datetime) -> CreditLot:
    """Set an overdue active lot to expired with zero remaining seconds and flush."""
    lot.remaining_seconds = 0
    lot.status = "expired"
    lot.updated_at = ensure_utc(updated_at)
    session.flush()
    return lot


def mark_lot_depleted(session: Session, lot: CreditLot, *, updated_at: datetime) -> CreditLot:
    """Set a fully spent active lot to depleted with zero remaining seconds and flush."""
    lot.remaining_seconds = 0
    lot.status = "depleted"
    lot.updated_at = ensure_utc(updated_at)
    session.flush()
    return lot


def create_allocation(session: Session, allocation: WalletAllocation) -> WalletAllocation:
    """Insert and flush a WalletAllocation inside the caller's active transaction."""
    session.add(allocation)
    session.flush()
    return allocation


def list_allocations_by_transaction(
    session: Session, transaction_id: UUID
) -> list[WalletAllocation]:
    """Return all WalletAllocation rows for a given transaction ordered by created_at ASC, id ASC."""
    stmt = (
        select(WalletAllocation)
        .where(WalletAllocation.transaction_id == transaction_id)
        .order_by(WalletAllocation.created_at.asc(), WalletAllocation.id.asc())
    )
    return list(session.execute(stmt).scalars().all())


def list_allocations_by_lot(
    session: Session, credit_lot_id: UUID
) -> list[WalletAllocation]:
    """Return all WalletAllocation rows for a given credit lot ordered by created_at ASC, id ASC."""
    stmt = (
        select(WalletAllocation)
        .where(WalletAllocation.credit_lot_id == credit_lot_id)
        .order_by(WalletAllocation.created_at.asc(), WalletAllocation.id.asc())
    )
    return list(session.execute(stmt).scalars().all())


def create_lease(
    session: Session, lease: EntertainmentSessionLease
) -> EntertainmentSessionLease:
    """Insert and flush an EntertainmentSessionLease inside the caller's transaction."""
    session.add(lease)
    session.flush()
    return lease


def get_lease_by_id(
    session: Session, lease_id: UUID
) -> EntertainmentSessionLease | None:
    """Return an EntertainmentSessionLease row by primary key if it exists."""
    return session.get(EntertainmentSessionLease, lease_id)


def get_lease_by_reservation_idempotency_key(
    session: Session, idempotency_key: str
) -> EntertainmentSessionLease | None:
    """Look up an EntertainmentSessionLease by its reservation idempotency key."""
    stmt = select(EntertainmentSessionLease).where(
        EntertainmentSessionLease.reservation_idempotency_key == idempotency_key
    )
    return session.execute(stmt).scalars().one_or_none()


def get_unsettled_lease_for_session(
    session: Session, entertainment_session_id: UUID
) -> EntertainmentSessionLease | None:
    """Return the active or unsettled_missing lease for an entertainment session, if any."""
    stmt = select(EntertainmentSessionLease).where(
        EntertainmentSessionLease.entertainment_session_id == entertainment_session_id,
        EntertainmentSessionLease.status.in_(("active", "unsettled_missing")),
    )
    return session.execute(stmt).scalars().one_or_none()


def create_reservation(
    session: Session, reservation: CreditLotReservation
) -> CreditLotReservation:
    """Insert and flush a CreditLotReservation inside the caller's transaction."""
    session.add(reservation)
    session.flush()
    return reservation


def list_reservations_for_lease(
    session: Session,
    lease_id: UUID,
    *,
    active_only: bool = False,
) -> list[CreditLotReservation]:
    """Return reservations for a lease ordered deterministically by lot FIFO order."""
    stmt = (
        select(CreditLotReservation)
        .join(CreditLot, CreditLotReservation.credit_lot_id == CreditLot.id)
        .where(CreditLotReservation.lease_id == lease_id)
    )
    if active_only:
        stmt = stmt.where(CreditLotReservation.status == "active")
    stmt = stmt.order_by(
        CreditLot.expires_at.asc(),
        CreditLot.created_at.asc(),
        CreditLot.id.asc(),
    )
    return list(session.execute(stmt).scalars().all())


def resolve_reservation(
    session: Session,
    reservation: CreditLotReservation,
    *,
    consumed_seconds: int,
    released_seconds: int,
    status: str,
    resolved_at: datetime,
) -> CreditLotReservation:
    """Resolve a reservation row with exact consumed/released counts and flush."""
    reservation.consumed_seconds = consumed_seconds
    reservation.released_seconds = released_seconds
    reservation.status = status
    reservation.resolved_at = ensure_utc(resolved_at)
    session.flush()
    return reservation


def create_lease_report(
    session: Session, report: EntertainmentLeaseReport
) -> EntertainmentLeaseReport:
    """Insert and flush an EntertainmentLeaseReport inside the caller's transaction."""
    session.add(report)
    session.flush()
    return report


def get_lease_report_by_lease_id(
    session: Session, lease_id: UUID
) -> EntertainmentLeaseReport | None:
    """Look up the durable settlement report for a lease."""
    stmt = select(EntertainmentLeaseReport).where(
        EntertainmentLeaseReport.lease_id == lease_id
    )
    return session.execute(stmt).scalars().one_or_none()


def get_lease_report_by_idempotency_key(
    session: Session, idempotency_key: str
) -> EntertainmentLeaseReport | None:
    """Look up an EntertainmentLeaseReport by its settlement idempotency key."""
    stmt = select(EntertainmentLeaseReport).where(
        EntertainmentLeaseReport.idempotency_key == idempotency_key
    )
    return session.execute(stmt).scalars().one_or_none()
