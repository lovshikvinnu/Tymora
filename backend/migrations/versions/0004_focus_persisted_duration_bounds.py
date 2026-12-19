"""focus_persisted_duration_bounds

Revision ID: 0004_focus_persisted_duration_bounds
Revises: 0003_focus_policy_reassignment_audit
Create Date: 2026-12-19 22:45:00.000000

"""

from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0004_focus_persisted_duration_bounds"
down_revision: Union[str, Sequence[str], None] = "0003_focus_policy_reassignment_audit"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Frozen signed 32-bit integer bound embedded directly so this historical migration
# remains self-contained and deterministic regardless of future runtime constant changes.
_FROZEN_INT32_MAX = 2147483647


def _ensure_focus_partial_indexes() -> None:
    """Restore SQLite partial unique indexes skipped or altered during batch table rebuilds."""
    bind = op.get_bind()

    open_session_idx_sql = bind.execute(
        sa.text(
            "SELECT sql FROM sqlite_master "
            "WHERE type = 'index' AND name = 'uq_focus_sessions_single_open'"
        )
    ).scalar_one_or_none()
    if open_session_idx_sql is None or "status in ('active', 'paused', 'needs_review')" not in open_session_idx_sql.lower():
        if open_session_idx_sql is not None:
            op.execute("DROP INDEX uq_focus_sessions_single_open")
        op.create_index(
            "uq_focus_sessions_single_open",
            "focus_sessions",
            [sa.text("1")],
            unique=True,
            sqlite_where=sa.text("status IN ('active', 'paused', 'needs_review')"),
            postgresql_where=sa.text("status IN ('active', 'paused', 'needs_review')"),
        )

    open_segment_idx_sql = bind.execute(
        sa.text(
            "SELECT sql FROM sqlite_master "
            "WHERE type = 'index' AND name = 'uq_focus_segment_single_open'"
        )
    ).scalar_one_or_none()
    if open_segment_idx_sql is None or "ended_at is null" not in open_segment_idx_sql.lower():
        if open_segment_idx_sql is not None:
            op.execute("DROP INDEX uq_focus_segment_single_open")
        op.create_index(
            "uq_focus_segment_single_open",
            "focus_session_segments",
            ["focus_session_id"],
            unique=True,
            sqlite_where=sa.text("ended_at IS NULL"),
            postgresql_where=sa.text("ended_at IS NULL"),
        )


def upgrade() -> None:
    """Enforce portable 32-bit upper bounds on persisted focus duration columns."""
    if context.is_offline_mode():
        raise RuntimeError(
            "Migration 0004_focus_persisted_duration_bounds requires online execution because "
            "it validates existing focus_sessions, focus_session_segments, and "
            "focus_session_review_audits rows before applying portable 32-bit upper-bound CHECK "
            "constraints. Offline SQL generation cannot perform this preflight validation. "
            "Run alembic upgrade head against the target SQLite database."
        )

    bind = op.get_bind()

    invalid_sessions = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM focus_sessions "
            "WHERE total_active_seconds < 0 OR total_active_seconds > :max_int"
        ),
        {"max_int": _FROZEN_INT32_MAX},
    ).scalar_one()
    invalid_segments = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM focus_session_segments "
            "WHERE duration_seconds IS NOT NULL "
            "AND (duration_seconds < 0 OR duration_seconds > :max_int)"
        ),
        {"max_int": _FROZEN_INT32_MAX},
    ).scalar_one()
    invalid_audits = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM focus_session_review_audits "
            "WHERE raw_elapsed_seconds < 0 OR raw_elapsed_seconds > :max_int "
            "OR approved_active_seconds < 0 OR approved_active_seconds > :max_int"
        ),
        {"max_int": _FROZEN_INT32_MAX},
    ).scalar_one()

    if invalid_sessions or invalid_segments or invalid_audits:
        raise RuntimeError(
            "Cannot apply migration 0004_focus_persisted_duration_bounds: invalid historical "
            f"durations outside 0..{_FROZEN_INT32_MAX} found "
            f"(focus_sessions={invalid_sessions}, focus_session_segments={invalid_segments}, "
            f"focus_session_review_audits={invalid_audits}). No historical rows were modified."
        )

    with op.batch_alter_table("focus_sessions", schema=None) as batch_op:
        batch_op.create_check_constraint(
            "ck_focus_sessions_active_secs_max",
            f"total_active_seconds <= {_FROZEN_INT32_MAX}",
        )

    with op.batch_alter_table("focus_session_segments", schema=None) as batch_op:
        batch_op.create_check_constraint(
            "ck_focus_segments_duration_max",
            f"duration_seconds IS NULL OR duration_seconds <= {_FROZEN_INT32_MAX}",
        )

    with op.batch_alter_table("focus_session_review_audits", schema=None) as batch_op:
        batch_op.create_check_constraint(
            "ck_focus_review_audits_raw_max",
            f"raw_elapsed_seconds <= {_FROZEN_INT32_MAX}",
        )
        batch_op.create_check_constraint(
            "ck_focus_review_audits_approved_max",
            f"approved_active_seconds <= {_FROZEN_INT32_MAX}",
        )

    _ensure_focus_partial_indexes()


def downgrade() -> None:
    """Remove portable 32-bit upper-bound CHECK constraints from focus duration tables."""
    with op.batch_alter_table("focus_session_review_audits", schema=None) as batch_op:
        batch_op.drop_constraint("ck_focus_review_audits_approved_max", type_="check")
        batch_op.drop_constraint("ck_focus_review_audits_raw_max", type_="check")

    with op.batch_alter_table("focus_session_segments", schema=None) as batch_op:
        batch_op.drop_constraint("ck_focus_segments_duration_max", type_="check")

    with op.batch_alter_table("focus_sessions", schema=None) as batch_op:
        batch_op.drop_constraint("ck_focus_sessions_active_secs_max", type_="check")

    _ensure_focus_partial_indexes()
