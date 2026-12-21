"""Extension quote, authorization, debt lot, and focus settlement ORM models."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.constants import POSTGRES_INT32_MAX
from app.core.ids import new_uuid
from app.core.time import utc_now
from app.models.base import Base


class EntertainmentExtensionRequest(Base):
    """Non-binding extension quote record snapshotting policy terms and TTL."""

    __tablename__ = "entertainment_extension_requests"
    __table_args__ = (
        CheckConstraint(
            f"requested_seconds > 0 AND requested_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_ext_requests_requested_secs",
        ),
        CheckConstraint(
            f"quoted_outstanding_debt_seconds >= 0 "
            f"AND quoted_outstanding_debt_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_ext_requests_quoted_debt_secs",
        ),
        CheckConstraint(
            f"quoted_productive_repayment_seconds >= 0 "
            f"AND quoted_productive_repayment_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_ext_requests_quoted_repay_secs",
        ),
        Index("ix_ext_requests_session", "entertainment_session_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    entertainment_session_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("entertainment_sessions.id"),
        nullable=False,
    )
    policy_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("entertainment_policies.id"),
        nullable=False,
    )
    reward_policy_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("reward_policies.id"),
        nullable=False,
    )
    requested_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    quoted_outstanding_debt_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    quoted_productive_repayment_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    authorization: Mapped["ExtensionAuthorization | None"] = relationship(
        back_populates="request",
        uselist=False,
        cascade="save-update, merge",
    )


class ExtensionAuthorization(Base):
    """Explicitly confirmed extension authorization tracking cumulative usage."""

    __tablename__ = "extension_authorizations"
    __table_args__ = (
        CheckConstraint(
            f"approved_seconds > 0 AND approved_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_ext_auth_approved_secs",
        ),
        CheckConstraint(
            "consumed_seconds >= 0 AND consumed_seconds <= approved_seconds",
            name="ck_ext_auth_consumed_bounds",
        ),
        CheckConstraint(
            "released_seconds >= 0 AND released_seconds <= approved_seconds",
            name="ck_ext_auth_released_bounds",
        ),
        CheckConstraint(
            "status IN ('active', 'consumed', 'released', 'revoked')",
            name="ck_ext_auth_status",
        ),
        CheckConstraint(
            "(status != 'active') OR "
            "(consumed_seconds < approved_seconds AND released_seconds = 0 "
            "AND released_at IS NULL AND resolved_at IS NULL AND revocation_reason IS NULL)",
            name="ck_ext_auth_active_state",
        ),
        CheckConstraint(
            "(status != 'consumed') OR "
            "(consumed_seconds = approved_seconds AND released_seconds = 0 "
            "AND released_at IS NULL AND resolved_at IS NOT NULL AND revocation_reason IS NULL)",
            name="ck_ext_auth_consumed_state",
        ),
        CheckConstraint(
            "(status != 'released') OR "
            "(consumed_seconds < approved_seconds "
            "AND released_seconds = approved_seconds - consumed_seconds "
            "AND released_at IS NOT NULL AND resolved_at IS NOT NULL "
            "AND revocation_reason IS NULL)",
            name="ck_ext_auth_released_state",
        ),
        CheckConstraint(
            "(status != 'revoked') OR "
            "(consumed_seconds < approved_seconds "
            "AND released_seconds = approved_seconds - consumed_seconds "
            "AND released_at IS NOT NULL AND resolved_at IS NOT NULL "
            "AND revocation_reason IS NOT NULL AND length(trim(revocation_reason)) >= 1)",
            name="ck_ext_auth_revoked_state",
        ),
        UniqueConstraint("request_id", name="uq_extension_authorizations_request"),
        UniqueConstraint("idempotency_key", name="uq_extension_authorizations_idempotency"),
        Index(
            "uq_ext_auth_single_active_per_session",
            "entertainment_session_id",
            unique=True,
            sqlite_where=text("status = 'active'"),
            postgresql_where=text("status = 'active'"),
        ),
        Index("ix_extension_authorizations_session", "entertainment_session_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    request_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("entertainment_extension_requests.id"),
        nullable=False,
    )
    entertainment_session_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("entertainment_sessions.id"),
        nullable=False,
    )
    policy_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("entertainment_policies.id"),
        nullable=False,
    )
    approved_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    consumed_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    released_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revocation_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    request: Mapped["EntertainmentExtensionRequest"] = relationship(
        back_populates="authorization"
    )
    debt_lots: Mapped[list["DebtLot"]] = relationship(
        back_populates="extension_authorization",
        cascade="save-update, merge",
    )


class DebtLot(Base):
    """Immutable non-expiring debt grant created from an accepted extension lease report."""

    __tablename__ = "debt_lots"
    __table_args__ = (
        CheckConstraint(
            f"amount_seconds > 0 AND amount_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_debt_lots_amount_secs",
        ),
        UniqueConstraint("lease_report_id", name="uq_debt_lots_lease_report"),
        Index("ix_debt_lots_fifo", "created_at", "id"),
        Index("ix_debt_lots_auth", "extension_authorization_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    extension_authorization_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("extension_authorizations.id"),
        nullable=False,
    )
    lease_report_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("entertainment_lease_reports.id"),
        nullable=False,
    )
    amount_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    extension_authorization: Mapped["ExtensionAuthorization"] = relationship(
        back_populates="debt_lots"
    )
    repayment_allocations: Mapped[list["DebtRepaymentAllocation"]] = relationship(
        back_populates="debt_lot",
        cascade="save-update, merge",
    )


class FocusRewardSettlement(Base):
    """Durable single reward settlement record for a completed focus session."""

    __tablename__ = "focus_reward_settlements"
    __table_args__ = (
        CheckConstraint(
            f"gross_reward_seconds >= 0 AND gross_reward_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_focus_reward_settlements_gross_bounds",
        ),
        CheckConstraint(
            f"debt_repaid_seconds >= 0 AND debt_repaid_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_focus_reward_settlements_debt_bounds",
        ),
        CheckConstraint(
            f"wallet_requested_seconds >= 0 AND wallet_requested_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_focus_reward_settlements_wallet_req_bounds",
        ),
        CheckConstraint(
            f"wallet_granted_seconds >= 0 AND wallet_granted_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_focus_reward_settlements_wallet_grant_bounds",
        ),
        CheckConstraint(
            f"cap_forfeited_seconds >= 0 AND cap_forfeited_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_focus_reward_settlements_cap_forfeit_bounds",
        ),
        CheckConstraint(
            "gross_reward_seconds = debt_repaid_seconds + wallet_requested_seconds",
            name="ck_focus_reward_settlements_gross_sum",
        ),
        CheckConstraint(
            "wallet_requested_seconds = wallet_granted_seconds + cap_forfeited_seconds",
            name="ck_focus_reward_settlements_wallet_sum",
        ),
        UniqueConstraint("focus_session_id", name="uq_focus_reward_settlements_session"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    focus_session_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("focus_sessions.id"),
        nullable=False,
    )
    gross_reward_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    debt_repaid_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    wallet_requested_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    wallet_granted_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    cap_forfeited_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    repayment_allocations: Mapped[list["DebtRepaymentAllocation"]] = relationship(
        back_populates="settlement",
        cascade="save-update, merge",
    )


class DebtRepaymentAllocation(Base):
    """Append-only FIFO repayment allocation linking a settlement to a debt lot."""

    __tablename__ = "debt_repayment_allocations"
    __table_args__ = (
        CheckConstraint(
            f"seconds_repaid > 0 AND seconds_repaid <= {POSTGRES_INT32_MAX}",
            name="ck_debt_repayment_alloc_secs",
        ),
        UniqueConstraint(
            "settlement_id",
            "debt_lot_id",
            name="uq_debt_repayment_alloc_settlement_lot",
        ),
        Index("ix_debt_repayment_alloc_lot", "debt_lot_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    settlement_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("focus_reward_settlements.id"),
        nullable=False,
    )
    debt_lot_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("debt_lots.id"),
        nullable=False,
    )
    seconds_repaid: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    settlement: Mapped["FocusRewardSettlement"] = relationship(
        back_populates="repayment_allocations"
    )
    debt_lot: Mapped["DebtLot"] = relationship(back_populates="repayment_allocations")
