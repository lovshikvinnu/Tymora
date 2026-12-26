"""Shared entertainment clock and lease-bound usage accumulator (Slice N).

Core invariants:
- One shared clock runs when >= 1 verified configured entertainment app is active.
- Multiple configured apps or multiple processes never multiply consumption.
- Productive apps do not cancel entertainment usage.
- The 60-second process-transition grace is NOT free allowance and NEVER charges idle time.
- Monotonic clock drives elapsed intervals; UTC drives signed lease validity checks only.
- Never invents usage on monitor errors, clock discontinuity, sleep/hibernation, or restarts.
- Never grants or extends leases and never treats ``health_state='recovering'`` as permission.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from typing import Literal

from tymora_agent.monitoring.models import ActiveAppSnapshot
from tymora_agent.reconciliation.models import ReconciliationOutcome
from tymora_agent.security.ed25519_verify import VerifiedLeaseContract

ClockStatus = Literal["idle", "running", "expired", "needs_attention"]

DEFAULT_MAX_WALL_MONO_DRIFT_SECONDS = 5.0
DEFAULT_MAX_TICK_DELTA_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class ClockTickOutcome:
    status: ClockStatus
    reason_code: str
    delta_charged_seconds: float
    reported_active_seconds: int
    remaining_authorized_seconds: int
    lease_expired: bool
    needs_attention: bool


@dataclass(frozen=True, slots=True)
class LeaseReportPayload:
    """Exact Stage 3.3 ``StandaloneLeaseReportRequest`` payload (immutable bytes)."""

    lease_id: str
    entertainment_session_id: str
    sequence_number: int
    entitlement_type: str
    reported_active_seconds: int
    request_body_json: str

    @property
    def request_body_bytes(self) -> bytes:
        return self.request_body_json.encode("utf-8")


class ClockAuthorizationError(RuntimeError):
    """Raised when attempting to start or bind the clock without verified authority."""


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("UTC timestamp must be timezone-aware.")
    return dt.astimezone(timezone.utc)


def start_clock_from_reconciliation(
    outcome: ReconciliationOutcome,
    *,
    now_monotonic: float,
    now_utc: datetime,
    max_wall_mono_drift_seconds: float = DEFAULT_MAX_WALL_MONO_DRIFT_SECONDS,
    max_tick_delta_seconds: float = DEFAULT_MAX_TICK_DELTA_SECONDS,
) -> SharedEntertainmentClock:
    """Construct a clock ONLY after clean backend reconciliation with a verified lease.

    Refuses ``recovering`` / ``needs_attention`` states and missing/unverified leases.
    """
    if outcome.status != "reconciled":
        raise ClockAuthorizationError(
            f"Cannot start entertainment clock when reconciliation status is {outcome.status!r} "
            f"(reason={outcome.reason_code!r})."
        )
    if outcome.verified_lease is None or outcome.unverified_active_lease:
        raise ClockAuthorizationError(
            "Cannot start entertainment clock without a cryptographically verified active lease."
        )
    return SharedEntertainmentClock(
        lease=outcome.verified_lease,
        start_monotonic=now_monotonic,
        start_utc=now_utc,
        max_wall_mono_drift_seconds=max_wall_mono_drift_seconds,
        max_tick_delta_seconds=max_tick_delta_seconds,
    )


class SharedEntertainmentClock:
    """Single shared monotonic entertainment clock bound to one verified signed lease."""

    def __init__(
        self,
        *,
        lease: VerifiedLeaseContract,
        start_monotonic: float,
        start_utc: datetime,
        max_wall_mono_drift_seconds: float = DEFAULT_MAX_WALL_MONO_DRIFT_SECONDS,
        max_tick_delta_seconds: float = DEFAULT_MAX_TICK_DELTA_SECONDS,
    ) -> None:
        if max_wall_mono_drift_seconds <= 0:
            raise ValueError("max_wall_mono_drift_seconds must be positive.")
        if max_tick_delta_seconds <= 0:
            raise ValueError("max_tick_delta_seconds must be positive.")
        start_u = _ensure_utc(start_utc)
        if start_u < lease.issued_at or start_u >= lease.expires_at:
            raise ClockAuthorizationError(
                "Verified lease is not currently valid at clock start UTC time."
            )
        if lease.authorized_seconds < 1:
            raise ClockAuthorizationError("Lease authorized_seconds must be >= 1.")

        self._lease = lease
        self._max_drift = float(max_wall_mono_drift_seconds)
        self._max_tick = float(max_tick_delta_seconds)
        self._last_mono = float(start_monotonic)
        self._last_utc = start_u
        self._last_active = False
        self._accumulated_seconds = 0.0
        self._expired = False
        self._needs_attention = False
        self._attention_reason: str | None = None

    @property
    def lease(self) -> VerifiedLeaseContract:
        return self._lease

    @property
    def reported_active_seconds(self) -> int:
        """Integer active seconds strictly bounded to ``[0, lease.authorized_seconds]``."""
        floored = int(math.floor(self._accumulated_seconds))
        return max(0, min(self._lease.authorized_seconds, floored))

    @property
    def remaining_authorized_seconds(self) -> int:
        return max(0, self._lease.authorized_seconds - self.reported_active_seconds)

    @property
    def lease_expired(self) -> bool:
        return self._expired

    @property
    def needs_attention(self) -> bool:
        return self._needs_attention

    @property
    def attention_reason(self) -> str | None:
        return self._attention_reason

    def tick(
        self,
        *,
        app_snapshot: ActiveAppSnapshot,
        now_monotonic: float,
        now_utc: datetime,
    ) -> ClockTickOutcome:
        """Advance the shared clock safely using monotonic intervals and UTC lease bounds."""
        current_utc = _ensure_utc(now_utc)
        current_mono = float(now_monotonic)

        mono_delta = current_mono - self._last_mono
        wall_delta = (current_utc - self._last_utc).total_seconds()

        if self._expired:
            return ClockTickOutcome(
                status="expired",
                reason_code="LEASE_ALREADY_EXPIRED",
                delta_charged_seconds=0.0,
                reported_active_seconds=self.reported_active_seconds,
                remaining_authorized_seconds=self.remaining_authorized_seconds,
                lease_expired=True,
                needs_attention=self._needs_attention,
            )

        # Signed lease expiry is authoritative even offline or during degraded monitoring.
        # Account ONLY the provably active monotonic portion up to the UTC expiry boundary,
        # conservatively excluding any positive wall-ahead drift and NEVER charging past expiry.
        if current_utc >= self._lease.expires_at:
            charged = 0.0
            if mono_delta < 0:
                self._needs_attention = True
                self._attention_reason = "MONOTONIC_BACKWARD_JUMP"
            elif wall_delta < 0:
                self._needs_attention = True
                self._attention_reason = "WALL_CLOCK_BACKWARD_JUMP"
            elif mono_delta > self._max_tick or abs(wall_delta - mono_delta) > self._max_drift:
                reason = (
                    "SLEEP_OR_SUSPEND_DETECTED"
                    if wall_delta - mono_delta > self._max_drift
                    else "CLOCK_DISCONTINUITY"
                )
                self._needs_attention = True
                self._attention_reason = reason
            elif app_snapshot.monitor_state != "running":
                self._needs_attention = True
                self._attention_reason = "MONITOR_DEGRADED"
            else:
                is_active = len(app_snapshot.active_app_ids) >= 1
                if self._last_active and is_active:
                    remaining_to_expiry_utc = max(
                        0.0, (self._lease.expires_at - self._last_utc).total_seconds()
                    )
                    positive_wall_ahead_drift = max(0.0, wall_delta - mono_delta)
                    conservative_expiry_bound = max(
                        0.0, remaining_to_expiry_utc - positive_wall_ahead_drift
                    )
                    headroom = max(
                        0.0, float(self._lease.authorized_seconds) - self._accumulated_seconds
                    )
                    charged = min(mono_delta, conservative_expiry_bound, headroom)
                    self._accumulated_seconds += charged

            self._expired = True
            self._last_mono = current_mono
            self._last_utc = current_utc
            self._last_active = False
            return ClockTickOutcome(
                status="expired",
                reason_code="LEASE_EXPIRED_UTC",
                delta_charged_seconds=charged,
                reported_active_seconds=self.reported_active_seconds,
                remaining_authorized_seconds=self.remaining_authorized_seconds,
                lease_expired=True,
                needs_attention=self._needs_attention,
            )

        # Check monotonic backwards jump (clock discontinuity).
        if mono_delta < 0:
            self._needs_attention = True
            self._attention_reason = "MONOTONIC_BACKWARD_JUMP"
            self._last_mono = current_mono
            self._last_utc = current_utc
            self._last_active = False
            return ClockTickOutcome(
                status="needs_attention",
                reason_code="MONOTONIC_BACKWARD_JUMP",
                delta_charged_seconds=0.0,
                reported_active_seconds=self.reported_active_seconds,
                remaining_authorized_seconds=self.remaining_authorized_seconds,
                lease_expired=False,
                needs_attention=True,
            )

        # Check wall-clock backwards jump even if within max_drift — never charge an uncertain interval!
        if wall_delta < 0:
            self._needs_attention = True
            self._attention_reason = "WALL_CLOCK_BACKWARD_JUMP"
            self._last_mono = current_mono
            self._last_utc = current_utc
            self._last_active = False
            return ClockTickOutcome(
                status="needs_attention",
                reason_code="WALL_CLOCK_BACKWARD_JUMP",
                delta_charged_seconds=0.0,
                reported_active_seconds=self.reported_active_seconds,
                remaining_authorized_seconds=self.remaining_authorized_seconds,
                lease_expired=False,
                needs_attention=True,
            )

        # Detect sleep/hibernation or large wall-vs-monotonic discontinuity — never invent usage!
        if mono_delta > self._max_tick or abs(wall_delta - mono_delta) > self._max_drift:
            reason = (
                "SLEEP_OR_SUSPEND_DETECTED"
                if wall_delta - mono_delta > self._max_drift
                else "CLOCK_DISCONTINUITY"
            )
            self._needs_attention = True
            self._attention_reason = reason
            self._last_mono = current_mono
            self._last_utc = current_utc
            self._last_active = False
            return ClockTickOutcome(
                status="needs_attention",
                reason_code=reason,
                delta_charged_seconds=0.0,
                reported_active_seconds=self.reported_active_seconds,
                remaining_authorized_seconds=self.remaining_authorized_seconds,
                lease_expired=False,
                needs_attention=True,
            )

        # Monitor error / degraded state: never fabricate usage during uncertain observation!
        if app_snapshot.monitor_state != "running":
            self._needs_attention = True
            self._attention_reason = "MONITOR_DEGRADED"
            self._last_mono = current_mono
            self._last_utc = current_utc
            self._last_active = False
            return ClockTickOutcome(
                status="needs_attention",
                reason_code="MONITOR_DEGRADED",
                delta_charged_seconds=0.0,
                reported_active_seconds=self.reported_active_seconds,
                remaining_authorized_seconds=self.remaining_authorized_seconds,
                lease_expired=False,
                needs_attention=True,
            )

        # Active iff >= 1 verified configured app is running (grace ids NEVER count!).
        is_active = len(app_snapshot.active_app_ids) >= 1
        charged = 0.0
        if self._last_active and is_active:
            headroom = max(0.0, float(self._lease.authorized_seconds) - self._accumulated_seconds)
            charged = min(mono_delta, headroom)
            self._accumulated_seconds += charged
            if self._accumulated_seconds >= float(self._lease.authorized_seconds):
                self._expired = True

        self._last_mono = current_mono
        self._last_utc = current_utc
        self._last_active = is_active

        if self._expired:
            return ClockTickOutcome(
                status="expired",
                reason_code="LEASE_ALLOWANCE_EXHAUSTED",
                delta_charged_seconds=charged,
                reported_active_seconds=self.reported_active_seconds,
                remaining_authorized_seconds=0,
                lease_expired=True,
                needs_attention=self._needs_attention,
            )
        return ClockTickOutcome(
            status="running" if is_active else "idle",
            reason_code="OK",
            delta_charged_seconds=charged,
            reported_active_seconds=self.reported_active_seconds,
            remaining_authorized_seconds=self.remaining_authorized_seconds,
            lease_expired=False,
            needs_attention=self._needs_attention,
        )

    def build_report_payload(self) -> LeaseReportPayload:
        """Freeze exact ``StandaloneLeaseReportRequest`` JSON bytes bound to this lease."""
        reported = self.reported_active_seconds
        body = json.dumps(
            {
                "entertainment_session_id": self._lease.entertainment_session_id,
                "sequence_number": self._lease.sequence_number,
                "entitlement_type": self._lease.entitlement_type,
                "reported_active_seconds": reported,
            },
            separators=(",", ":"),
        )
        return LeaseReportPayload(
            lease_id=self._lease.lease_id,
            entertainment_session_id=self._lease.entertainment_session_id,
            sequence_number=self._lease.sequence_number,
            entitlement_type=self._lease.entitlement_type,
            reported_active_seconds=reported,
            request_body_json=body,
        )
