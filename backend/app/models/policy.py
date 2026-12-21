"""Reward policy ORM model."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, Index, Integer, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.constants import POSTGRES_INT32_MAX
from app.core.ids import new_uuid
from app.core.time import utc_now
from app.models.base import Base


class RewardPolicy(Base):
    """Versioned reward policy governing earning rates, caps, and expiry."""

    __tablename__ = "reward_policies"
    __table_args__ = (
        CheckConstraint("earn_ratio_numerator >= 1", name="ck_reward_policies_ratio_num"),
        CheckConstraint(
            f"earn_ratio_numerator <= {POSTGRES_INT32_MAX}",
            name="ck_reward_policies_ratio_num_max",
        ),
        CheckConstraint("earn_ratio_denominator >= 1", name="ck_reward_policies_ratio_den"),
        CheckConstraint(
            f"earn_ratio_denominator <= {POSTGRES_INT32_MAX}",
            name="ck_reward_policies_ratio_den_max",
        ),
        CheckConstraint("max_balance_seconds >= 60", name="ck_reward_policies_max_balance"),
        CheckConstraint(
            f"max_balance_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_reward_policies_max_balance_max",
        ),
        CheckConstraint("credit_expiry_seconds >= 60", name="ck_reward_policies_expiry"),
        CheckConstraint(
            f"credit_expiry_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_reward_policies_expiry_max",
        ),
        CheckConstraint("min_earning_interval_seconds >= 1", name="ck_reward_policies_min_interval"),
        CheckConstraint(
            f"min_earning_interval_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_reward_policies_min_interval_max",
        ),
        Index(
            "uq_reward_policies_single_active",
            "is_active",
            unique=True,
            sqlite_where=text("is_active = 1"),
            postgresql_where=text("is_active = true"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    earn_ratio_numerator: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    earn_ratio_denominator: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    max_balance_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=10800)
    credit_expiry_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=172800)
    min_earning_interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class EntertainmentPolicy(Base):
    """Versioned entertainment policy governing extension and lease limits."""

    __tablename__ = "entertainment_policies"
    __table_args__ = (
        CheckConstraint(
            "max_extension_seconds >= 1",
            name="ck_entertainment_policies_max_ext",
        ),
        CheckConstraint(
            f"max_extension_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_entertainment_policies_max_ext_max",
        ),
        CheckConstraint(
            "max_outstanding_debt_seconds >= 1",
            name="ck_entertainment_policies_max_debt",
        ),
        CheckConstraint(
            f"max_outstanding_debt_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_entertainment_policies_max_debt_max",
        ),
        CheckConstraint(
            "max_outstanding_debt_seconds >= max_extension_seconds",
            name="ck_entertainment_policies_debt_ge_ext",
        ),
        CheckConstraint(
            "max_lease_seconds >= 1",
            name="ck_entertainment_policies_max_lease",
        ),
        CheckConstraint(
            f"max_lease_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_entertainment_policies_max_lease_max",
        ),
        Index(
            "uq_entertainment_policies_single_active",
            "is_active",
            unique=True,
            sqlite_where=text("is_active = 1"),
            postgresql_where=text("is_active = true"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    max_extension_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=900)
    max_outstanding_debt_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=3600)
    max_lease_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
