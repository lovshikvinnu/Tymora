"""Shared entertainment clock, lease accounting, and durable outbox delivery (Slice N)."""

from tymora_agent.accounting.clock import (
    DEFAULT_MAX_TICK_DELTA_SECONDS,
    DEFAULT_MAX_WALL_MONO_DRIFT_SECONDS,
    ClockAuthorizationError,
    ClockStatus,
    ClockTickOutcome,
    LeaseReportPayload,
    SharedEntertainmentClock,
    start_clock_from_reconciliation,
)
from tymora_agent.accounting.outbox_delivery import (
    DEFAULT_BASE_BACKOFF_SECONDS,
    DEFAULT_MAX_ATTEMPTS,
    DEFAULT_MAX_BACKOFF_SECONDS,
    DeliveryAttemptResult,
    deliver_pending_reports,
    persist_lease_report,
    requeue_needs_attention_report,
)

__all__ = [
    "ClockAuthorizationError",
    "ClockStatus",
    "ClockTickOutcome",
    "DEFAULT_BASE_BACKOFF_SECONDS",
    "DEFAULT_MAX_ATTEMPTS",
    "DEFAULT_MAX_BACKOFF_SECONDS",
    "DEFAULT_MAX_TICK_DELTA_SECONDS",
    "DEFAULT_MAX_WALL_MONO_DRIFT_SECONDS",
    "DeliveryAttemptResult",
    "LeaseReportPayload",
    "SharedEntertainmentClock",
    "deliver_pending_reports",
    "persist_lease_report",
    "requeue_needs_attention_report",
    "start_clock_from_reconciliation",
]
