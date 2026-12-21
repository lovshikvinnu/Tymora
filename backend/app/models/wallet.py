"""Wallet ledger, credit lots, allocations, and idempotency ORM models."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.constants import POSTGRES_INT32_MAX
from app.core.ids import new_uuid
from app.core.time import utc_now
from app.models.base import Base


class WalletTransaction(Base):
    """Immutable append-only wallet ledger entry."""

    __tablename__ = "wallet_transactions"
    __table_args__ = (
        CheckConstraint(
            "transaction_type IN ('earn', 'spend', 'expire')",
            name="ck_wallet_transactions_type",
        ),
        CheckConstraint("amount_seconds != 0", name="ck_wallet_transactions_nonzero"),
        CheckConstraint(
            "(transaction_type = 'earn' AND amount_seconds > 0) "
            "OR (transaction_type IN ('spend', 'expire') AND amount_seconds < 0)",
            name="ck_wallet_transactions_sign",
        ),
        Index(
            "uq_wallet_tx_focus_session",
            "focus_session_id",
            unique=True,
            sqlite_where=text("focus_session_id IS NOT NULL"),
            postgresql_where=text("focus_session_id IS NOT NULL"),
        ),
        Index(
            "uq_wallet_tx_entertainment_lease",
            "entertainment_lease_id",
            unique=True,
            sqlite_where=text("entertainment_lease_id IS NOT NULL"),
            postgresql_where=text("entertainment_lease_id IS NOT NULL"),
        ),
        Index(
            "uq_wallet_tx_idempotency",
            "transaction_type",
            "idempotency_key",
            unique=True,
            sqlite_where=text("idempotency_key IS NOT NULL"),
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
        Index("ix_wallet_transactions_created_at", "created_at"),
        Index("ix_wallet_transactions_entertainment_session", "entertainment_session_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    focus_session_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("focus_sessions.id"), nullable=True
    )
    entertainment_session_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("entertainment_sessions.id"), nullable=True
    )
    entertainment_lease_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("entertainment_session_leases.id"), nullable=True
    )
    policy_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("reward_policies.id"), nullable=True
    )
    transaction_type: Mapped[str] = mapped_column(String(20), nullable=False)
    amount_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    credit_lot: Mapped["CreditLot | None"] = relationship(
        back_populates="earn_transaction", uselist=False
    )
    allocations: Mapped[list["WalletAllocation"]] = relationship(
        back_populates="transaction"
    )


class CreditLot(Base):
    """Per-earning credit batch tracking remaining balance and 48-hour expiration."""

    __tablename__ = "credit_lots"
    __table_args__ = (
        CheckConstraint("initial_seconds > 0", name="ck_credit_lots_initial"),
        CheckConstraint(
            "remaining_seconds >= 0 AND remaining_seconds <= initial_seconds",
            name="ck_credit_lots_remaining",
        ),
        CheckConstraint(
            "status IN ('active', 'depleted', 'expired')",
            name="ck_credit_lots_status",
        ),
        Index("ix_credit_lots_fifo", "status", "expires_at", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    earn_transaction_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("wallet_transactions.id"),
        nullable=False,
        unique=True,
    )
    initial_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    remaining_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    earn_transaction: Mapped["WalletTransaction"] = relationship(back_populates="credit_lot")
    allocations: Mapped[list["WalletAllocation"]] = relationship(back_populates="credit_lot")
    reservations: Mapped[list["CreditLotReservation"]] = relationship(
        back_populates="credit_lot", cascade="save-update, merge"
    )


class CreditLotReservation(Base):
    """Per-lease reservation against a specific credit lot with partial audit accounting."""

    __tablename__ = "credit_lot_reservations"
    __table_args__ = (
        CheckConstraint(
            f"reserved_seconds > 0 AND reserved_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_credit_lot_res_reserved_secs",
        ),
        CheckConstraint(
            "consumed_seconds >= 0 AND consumed_seconds <= reserved_seconds",
            name="ck_credit_lot_res_consumed_bounds",
        ),
        CheckConstraint(
            "released_seconds >= 0 AND released_seconds <= reserved_seconds",
            name="ck_credit_lot_res_released_bounds",
        ),
        CheckConstraint(
            "status IN ('active', 'consumed', 'partially_consumed', 'released')",
            name="ck_credit_lot_res_status",
        ),
        CheckConstraint(
            "(status != 'active') OR "
            "(consumed_seconds = 0 AND released_seconds = 0 AND resolved_at IS NULL)",
            name="ck_credit_lot_res_active_zero",
        ),
        CheckConstraint(
            "(status = 'active') OR "
            "(consumed_seconds + released_seconds = reserved_seconds AND resolved_at IS NOT NULL)",
            name="ck_credit_lot_res_resolved_sum",
        ),
        CheckConstraint(
            "(status != 'consumed') OR "
            "(consumed_seconds = reserved_seconds AND released_seconds = 0)",
            name="ck_credit_lot_res_consumed_exact",
        ),
        CheckConstraint(
            "(status != 'partially_consumed') OR "
            "(consumed_seconds > 0 AND released_seconds > 0)",
            name="ck_credit_lot_res_partial_both",
        ),
        CheckConstraint(
            "(status != 'released') OR "
            "(consumed_seconds = 0 AND released_seconds = reserved_seconds)",
            name="ck_credit_lot_res_released_exact",
        ),
        UniqueConstraint("lease_id", "credit_lot_id", name="uq_credit_lot_res_lease_lot"),
        Index("ix_credit_lot_res_lot_status", "credit_lot_id", "status"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    lease_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("entertainment_session_leases.id"), nullable=False
    )
    credit_lot_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("credit_lots.id"), nullable=False
    )
    reserved_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    consumed_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    released_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    credit_lot: Mapped["CreditLot"] = relationship(back_populates="reservations")


class WalletAllocation(Base):
    """Audit link between spend/expire transactions and the credit lots deducted."""

    __tablename__ = "wallet_allocations"
    __table_args__ = (
        CheckConstraint("seconds_deducted > 0", name="ck_wallet_allocations_seconds"),
        UniqueConstraint("transaction_id", "credit_lot_id", name="uq_wallet_allocation_tx_lot"),
        Index("ix_wallet_allocations_lot", "credit_lot_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    transaction_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("wallet_transactions.id"), nullable=False
    )
    credit_lot_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("credit_lots.id"), nullable=False
    )
    seconds_deducted: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    transaction: Mapped["WalletTransaction"] = relationship(back_populates="allocations")
    credit_lot: Mapped["CreditLot"] = relationship(back_populates="allocations")


class IdempotencyRecord(Base):
    """Cached response store for idempotent mutating endpoints."""

    __tablename__ = "idempotency_records"
    __table_args__ = (
        UniqueConstraint("operation", "idempotency_key", name="uq_idempotency_op_key"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    operation: Mapped[str] = mapped_column(String(40), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_status: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
