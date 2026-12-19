"""Repository queries for wallet transactions, credit lots, and allocations."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.time import ensure_utc
from app.models.focus import FocusSession
from app.models.wallet import CreditLot, WalletAllocation, WalletTransaction


def get_focus_session_by_id(session: Session, focus_session_id: UUID) -> FocusSession | None:
    """Return a FocusSession row by primary key if it exists."""
    return session.get(FocusSession, focus_session_id)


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


def list_available_active_lots(session: Session, *, now_utc: datetime) -> list[CreditLot]:
    """Return currently available active lots ordered by expires_at ASC, created_at ASC, id ASC."""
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


def sum_available_balance(session: Session, *, now_utc: datetime) -> int:
    """Return the sum of remaining_seconds across active, unexpired, positive-balance lots."""
    cutoff = ensure_utc(now_utc)
    stmt = select(func.coalesce(func.sum(CreditLot.remaining_seconds), 0)).where(
        CreditLot.status == "active",
        CreditLot.expires_at > cutoff,
        CreditLot.remaining_seconds > 0,
    )
    return int(session.execute(stmt).scalar_one())


def sum_all_lot_remaining_seconds(session: Session) -> int:
    """Return the sum of remaining_seconds across all credit lots for ledger reconciliation."""
    stmt = select(func.coalesce(func.sum(CreditLot.remaining_seconds), 0))
    return int(session.execute(stmt).scalar_one())


def mark_lot_expired(session: Session, lot: CreditLot, *, updated_at: datetime) -> CreditLot:
    """Set an overdue active lot to expired with zero remaining seconds and flush."""
    lot.remaining_seconds = 0
    lot.status = "expired"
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
