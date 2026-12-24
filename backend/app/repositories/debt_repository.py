"""Flush-only repository queries for extension requests, authorizations, and debt."""

from dataclasses import dataclass
from datetime import datetime
import logging
from uuid import UUID

from sqlalchemy import func, literal, select, union_all
from sqlalchemy.orm import Session

from app.core.exceptions import InternalError
from app.core.time import coerce_utc
from app.models.debt import (
    DebtLot,
    DebtRepaymentAllocation,
    EntertainmentExtensionRequest,
    ExtensionAuthorization,
    FocusRewardSettlement,
)
from app.models.entertainment import EntertainmentLeaseReport, EntertainmentSessionLease
from app.models.policy import EntertainmentPolicy

logger = logging.getLogger(__name__)


def get_entertainment_policy_by_id(
    session: Session, policy_id: UUID
) -> EntertainmentPolicy | None:
    """Return an EntertainmentPolicy row by primary key if it exists."""
    return session.get(EntertainmentPolicy, policy_id)


def create_extension_request(
    session: Session, request: EntertainmentExtensionRequest
) -> EntertainmentExtensionRequest:
    """Insert and flush an EntertainmentExtensionRequest inside the caller's transaction."""
    session.add(request)
    session.flush()
    return request


def get_extension_request_by_id(
    session: Session, request_id: UUID
) -> EntertainmentExtensionRequest | None:
    """Return an EntertainmentExtensionRequest row by primary key if it exists."""
    return session.get(EntertainmentExtensionRequest, request_id)


def create_extension_authorization(
    session: Session, authorization: ExtensionAuthorization
) -> ExtensionAuthorization:
    """Insert and flush an ExtensionAuthorization inside the caller's transaction."""
    session.add(authorization)
    session.flush()
    return authorization


def get_extension_authorization_by_id(
    session: Session, authorization_id: UUID
) -> ExtensionAuthorization | None:
    """Return an ExtensionAuthorization row by primary key if it exists."""
    return session.get(ExtensionAuthorization, authorization_id)


def get_extension_authorization_by_request_id(
    session: Session, request_id: UUID
) -> ExtensionAuthorization | None:
    """Return the ExtensionAuthorization created for a given extension request, if any."""
    stmt = select(ExtensionAuthorization).where(
        ExtensionAuthorization.request_id == request_id
    )
    return session.execute(stmt).scalars().one_or_none()


def get_extension_authorization_by_idempotency_key(
    session: Session, idempotency_key: str
) -> ExtensionAuthorization | None:
    """Return an ExtensionAuthorization matching its confirmation idempotency key."""
    stmt = select(ExtensionAuthorization).where(
        ExtensionAuthorization.idempotency_key == idempotency_key
    )
    return session.execute(stmt).scalars().one_or_none()


def get_active_extension_authorization_for_session(
    session: Session, entertainment_session_id: UUID
) -> ExtensionAuthorization | None:
    """Return the currently active ExtensionAuthorization for a session, if any."""
    stmt = select(ExtensionAuthorization).where(
        ExtensionAuthorization.entertainment_session_id == entertainment_session_id,
        ExtensionAuthorization.status == "active",
    )
    return session.execute(stmt).scalars().one_or_none()


def has_any_extension_authorization_for_session(
    session: Session, entertainment_session_id: UUID
) -> bool:
    """Return True if any ExtensionAuthorization row (any status) exists for a session."""
    stmt = (
        select(func.count(ExtensionAuthorization.id))
        .where(ExtensionAuthorization.entertainment_session_id == entertainment_session_id)
    )
    return int(session.execute(stmt).scalar_one()) > 0


def list_extension_authorizations_for_session(
    session: Session,
    entertainment_session_id: UUID,
    *,
    status: str | None = None,
) -> list[ExtensionAuthorization]:
    """List ExtensionAuthorization rows for a session ordered deterministically."""
    stmt = select(ExtensionAuthorization).where(
        ExtensionAuthorization.entertainment_session_id == entertainment_session_id
    )
    if status is not None:
        stmt = stmt.where(ExtensionAuthorization.status == status)
    stmt = stmt.order_by(
        ExtensionAuthorization.confirmed_at.asc(),
        ExtensionAuthorization.id.asc(),
    )
    return list(session.execute(stmt).scalars().all())


def sum_active_extension_exposure(session: Session) -> int:
    """Return total remaining unconsumed approved seconds across all active authorizations."""
    stmt = select(
        func.coalesce(
            func.sum(
                ExtensionAuthorization.approved_seconds
                - ExtensionAuthorization.consumed_seconds
            ),
            0,
        )
    ).where(ExtensionAuthorization.status == "active")
    return int(session.execute(stmt).scalar_one())


def create_debt_lot(session: Session, lot: DebtLot) -> DebtLot:
    """Insert and flush a DebtLot inside the caller's transaction."""
    session.add(lot)
    session.flush()
    return lot


def get_debt_lot_by_id(session: Session, lot_id: UUID) -> DebtLot | None:
    """Return a DebtLot row by primary key if it exists."""
    return session.get(DebtLot, lot_id)


def get_debt_lot_by_lease_report_id(
    session: Session, lease_report_id: UUID
) -> DebtLot | None:
    """Return the DebtLot linked to a specific lease report, if any."""
    stmt = select(DebtLot).where(DebtLot.lease_report_id == lease_report_id)
    return session.execute(stmt).scalars().one_or_none()


def sum_debt_lots_total(session: Session) -> int:
    """Return the sum of amount_seconds across all DebtLot rows."""
    stmt = select(func.coalesce(func.sum(DebtLot.amount_seconds), 0))
    return int(session.execute(stmt).scalar_one())


def sum_debt_lots_for_authorization(
    session: Session, authorization_id: UUID
) -> int:
    """Return the sum of debt lot amount_seconds linked to a given authorization."""
    stmt = select(func.coalesce(func.sum(DebtLot.amount_seconds), 0)).where(
        DebtLot.extension_authorization_id == authorization_id
    )
    return int(session.execute(stmt).scalar_one())


def list_debt_lots_fifo(session: Session) -> list[DebtLot]:
    """Return all DebtLot rows ordered deterministically FIFO (created_at ASC, id ASC)."""
    stmt = select(DebtLot).order_by(DebtLot.created_at.asc(), DebtLot.id.asc())
    return list(session.execute(stmt).scalars().all())


def sum_repaid_by_debt_lot(
    session: Session, *, lot_ids: list[UUID] | None = None
) -> dict[UUID, int]:
    """Return mapping of debt_lot_id -> total seconds_repaid across allocations."""
    if lot_ids is not None and len(lot_ids) == 0:
        return {}
    stmt = select(
        DebtRepaymentAllocation.debt_lot_id,
        func.coalesce(func.sum(DebtRepaymentAllocation.seconds_repaid), 0),
    ).group_by(DebtRepaymentAllocation.debt_lot_id)
    if lot_ids is not None:
        stmt = stmt.where(DebtRepaymentAllocation.debt_lot_id.in_(lot_ids))
    return {lot_id: int(total) for lot_id, total in session.execute(stmt).all()}


def list_open_debt_lots_fifo(session: Session) -> list[tuple[DebtLot, int]]:
    """Return (DebtLot, remaining_debt_seconds) pairs with unpaid > 0 in FIFO order.

    Fails closed with ``InternalError`` if any debt lot has repayment allocations
    exceeding its granted ``amount_seconds`` or negative repayments.
    """
    lots = list_debt_lots_fifo(session)
    if not lots:
        return []
    repaid_map = sum_repaid_by_debt_lot(session, lot_ids=[lot.id for lot in lots])
    open_lots: list[tuple[DebtLot, int]] = []
    for lot in lots:
        repaid_seconds = repaid_map.get(lot.id, 0)
        if repaid_seconds < 0 or repaid_seconds > lot.amount_seconds:
            logger.error(
                "Debt accounting corruption for debt_lot=%s: repaid_seconds=%d, amount_seconds=%d.",
                lot.id,
                repaid_seconds,
                lot.amount_seconds,
            )
            raise InternalError(
                "Debt accounting invariant violated: debt lot repaid seconds exceed granted amount.",
                details={
                    "debt_lot_id": str(lot.id),
                    "amount_seconds": lot.amount_seconds,
                    "repaid_seconds": repaid_seconds,
                },
            )
        remaining = lot.amount_seconds - repaid_seconds
        if remaining > 0:
            open_lots.append((lot, remaining))
    return open_lots


def create_focus_reward_settlement(
    session: Session, settlement: FocusRewardSettlement
) -> FocusRewardSettlement:
    """Insert and flush a FocusRewardSettlement inside the caller's transaction."""
    session.add(settlement)
    session.flush()
    return settlement


def get_settlement_by_focus_session(
    session: Session, focus_session_id: UUID
) -> FocusRewardSettlement | None:
    """Return the FocusRewardSettlement for a focus session if one exists."""
    stmt = select(FocusRewardSettlement).where(
        FocusRewardSettlement.focus_session_id == focus_session_id
    )
    return session.execute(stmt).scalars().one_or_none()


def create_debt_repayment_allocation(
    session: Session, allocation: DebtRepaymentAllocation
) -> DebtRepaymentAllocation:
    """Insert and flush a DebtRepaymentAllocation inside the caller's transaction."""
    session.add(allocation)
    session.flush()
    return allocation


def list_repayment_allocations_by_settlement(
    session: Session, settlement_id: UUID
) -> list[DebtRepaymentAllocation]:
    """Return repayment allocations for a settlement ordered deterministically."""
    stmt = (
        select(DebtRepaymentAllocation)
        .where(DebtRepaymentAllocation.settlement_id == settlement_id)
        .order_by(DebtRepaymentAllocation.created_at.asc(), DebtRepaymentAllocation.id.asc())
    )
    return list(session.execute(stmt).scalars().all())


def list_repayment_allocations_by_debt_lot(
    session: Session, debt_lot_id: UUID
) -> list[DebtRepaymentAllocation]:
    """Return repayment allocations for a debt lot ordered deterministically."""
    stmt = (
        select(DebtRepaymentAllocation)
        .where(DebtRepaymentAllocation.debt_lot_id == debt_lot_id)
        .order_by(DebtRepaymentAllocation.created_at.asc(), DebtRepaymentAllocation.id.asc())
    )
    return list(session.execute(stmt).scalars().all())


def sum_total_debt_repaid(session: Session) -> int:
    """Return the total seconds repaid across all DebtRepaymentAllocation rows."""
    stmt = select(func.coalesce(func.sum(DebtRepaymentAllocation.seconds_repaid), 0))
    return int(session.execute(stmt).scalar_one())


def sum_outstanding_debt(session: Session) -> int:
    """Return outstanding debt = sum(debt_lots.amount_seconds) - sum(repayments).

    Fails closed with ``InternalError`` if total repayments exceed total debt lots.
    """
    debt_total = sum_debt_lots_total(session)
    repaid_total = sum_total_debt_repaid(session)
    outstanding = debt_total - repaid_total
    if outstanding < 0:
        logger.error(
            "Debt accounting invariant violated: debt_lots=%d < repaid=%d.",
            debt_total,
            repaid_total,
        )
        raise InternalError(
            "Debt accounting invariant violated: total repaid seconds exceed total debt lots.",
            details={"debt_lots_total": debt_total, "repaid_total": repaid_total},
        )
    return outstanding


def list_leases_for_authorization(
    session: Session, extension_authorization_id: UUID
) -> list[EntertainmentSessionLease]:
    """Return leases linked to an ExtensionAuthorization ordered by sequence_number."""
    stmt = (
        select(EntertainmentSessionLease)
        .where(
            EntertainmentSessionLease.extension_authorization_id
            == extension_authorization_id
        )
        .order_by(
            EntertainmentSessionLease.sequence_number.asc(),
            EntertainmentSessionLease.id.asc(),
        )
    )
    return list(session.execute(stmt).scalars().all())


def get_unsettled_lease_for_authorization(
    session: Session, extension_authorization_id: UUID
) -> EntertainmentSessionLease | None:
    """Return an active or unsettled_missing lease linked to an authorization, if any."""
    stmt = select(EntertainmentSessionLease).where(
        EntertainmentSessionLease.extension_authorization_id == extension_authorization_id,
        EntertainmentSessionLease.status.in_(("active", "unsettled_missing")),
    )
    return session.execute(stmt).scalars().one_or_none()


def get_lease_report_with_debt_lot(
    session: Session, lease_id: UUID
) -> tuple[EntertainmentLeaseReport | None, DebtLot | None]:
    """Return (EntertainmentLeaseReport, DebtLot | None) for a given lease_id."""
    stmt = select(EntertainmentLeaseReport).where(
        EntertainmentLeaseReport.lease_id == lease_id
    )
    report = session.execute(stmt).scalars().one_or_none()
    if report is None:
        return None, None
    return report, get_debt_lot_by_lease_report_id(session, report.id)


@dataclass(frozen=True, slots=True)
class DebtTransactionRow:
    """Read-only union row representing either a DebtLot grant or DebtRepaymentAllocation."""

    id: UUID
    transaction_type: str
    amount_seconds: int
    debt_lot_id: UUID
    extension_authorization_id: UUID | None
    lease_report_id: UUID | None
    repayment_allocation_id: UUID | None
    settlement_id: UUID | None
    focus_session_id: UUID | None
    created_at: datetime


def _parse_uuid(value: UUID | str) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


def _parse_optional_uuid(value: UUID | str | None) -> UUID | None:
    if value is None or isinstance(value, UUID):
        return value
    return UUID(str(value))


def _parse_utc_datetime(value: datetime | str) -> datetime:
    if isinstance(value, datetime):
        return coerce_utc(value)
    return coerce_utc(datetime.fromisoformat(str(value)))


def _grant_transactions_select():
    return select(
        DebtLot.id.label("id"),
        literal("grant").label("transaction_type"),
        DebtLot.amount_seconds.label("amount_seconds"),
        DebtLot.id.label("debt_lot_id"),
        DebtLot.extension_authorization_id.label("extension_authorization_id"),
        DebtLot.lease_report_id.label("lease_report_id"),
        literal(None).label("repayment_allocation_id"),
        literal(None).label("settlement_id"),
        literal(None).label("focus_session_id"),
        DebtLot.created_at.label("created_at"),
    )


def _repay_transactions_select():
    return select(
        DebtRepaymentAllocation.id.label("id"),
        literal("repay").label("transaction_type"),
        (-DebtRepaymentAllocation.seconds_repaid).label("amount_seconds"),
        DebtRepaymentAllocation.debt_lot_id.label("debt_lot_id"),
        literal(None).label("extension_authorization_id"),
        literal(None).label("lease_report_id"),
        DebtRepaymentAllocation.id.label("repayment_allocation_id"),
        DebtRepaymentAllocation.settlement_id.label("settlement_id"),
        FocusRewardSettlement.focus_session_id.label("focus_session_id"),
        DebtRepaymentAllocation.created_at.label("created_at"),
    ).join(
        FocusRewardSettlement,
        DebtRepaymentAllocation.settlement_id == FocusRewardSettlement.id,
    )


def list_debt_transactions(
    session: Session,
    *,
    transaction_type: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> list[DebtTransactionRow]:
    """List debt grant and repayment history ordered deterministically (created_at DESC, id DESC)."""
    if transaction_type == "grant":
        source = _grant_transactions_select().subquery()
    elif transaction_type == "repay":
        source = _repay_transactions_select().subquery()
    else:
        source = union_all(
            _grant_transactions_select(),
            _repay_transactions_select(),
        ).subquery()

    stmt = (
        select(source)
        .order_by(source.c.created_at.desc(), source.c.id.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = session.execute(stmt).mappings().all()
    return [
        DebtTransactionRow(
            id=_parse_uuid(row["id"]),
            transaction_type=str(row["transaction_type"]),
            amount_seconds=int(row["amount_seconds"]),
            debt_lot_id=_parse_uuid(row["debt_lot_id"]),
            extension_authorization_id=_parse_optional_uuid(
                row["extension_authorization_id"]
            ),
            lease_report_id=_parse_optional_uuid(row["lease_report_id"]),
            repayment_allocation_id=_parse_optional_uuid(row["repayment_allocation_id"]),
            settlement_id=_parse_optional_uuid(row["settlement_id"]),
            focus_session_id=_parse_optional_uuid(row["focus_session_id"]),
            created_at=_parse_utc_datetime(row["created_at"]),
        )
        for row in rows
    ]


def count_debt_transactions(
    session: Session,
    *,
    transaction_type: str | None = None,
) -> int:
    """Count total debt grant and/or repayment history entries."""
    if transaction_type == "grant":
        return int(
            session.execute(select(func.count()).select_from(DebtLot)).scalar_one()
        )
    if transaction_type == "repay":
        return int(
            session.execute(
                select(func.count()).select_from(DebtRepaymentAllocation)
            ).scalar_one()
        )
    grant_count = int(
        session.execute(select(func.count()).select_from(DebtLot)).scalar_one()
    )
    repay_count = int(
        session.execute(
            select(func.count()).select_from(DebtRepaymentAllocation)
        ).scalar_one()
    )
    return grant_count + repay_count
