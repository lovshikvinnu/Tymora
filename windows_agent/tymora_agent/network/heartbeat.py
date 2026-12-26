"""Privacy-minimal heartbeat payload and bounded non-overlapping background worker (Slice I)."""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import threading
from typing import Callable, Literal
from uuid import UUID

from tymora_agent.network.errors import (
    AuthenticationError,
    DeviceRevokedError,
    HeartbeatValidationError,
    NetworkError,
)
from tymora_agent.security.credential_store import DeviceCredential

HealthState = Literal["healthy", "recovering", "needs_attention"]
ALLOWED_HEALTH_STATES = frozenset({"healthy", "recovering", "needs_attention"})
MAX_PENDING_REPORT_COUNT = 100000
MAX_ACTIVE_TARGET_IDS = 256
DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 60.0
DEFAULT_BACKOFF_BASE_SECONDS = 5.0
DEFAULT_BACKOFF_MAX_SECONDS = 60.0


def _validate_uuidv4_str(value: str | UUID) -> str:
    if isinstance(value, UUID):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = UUID(value.strip())
        except ValueError as exc:
            raise HeartbeatValidationError(f"Invalid target UUID: {value!r}") from exc
    else:
        raise HeartbeatValidationError("active_target_ids entries must be UUIDv4 strings.")
    if parsed.version != 4:
        raise HeartbeatValidationError(f"Target ID must be UUIDv4: {parsed}")
    return str(parsed)


@dataclass(frozen=True, slots=True)
class HeartbeatPayload:
    """Strict privacy-minimal payload matching backend ``AgentHeartbeatRequest``."""

    health_state: HealthState = "recovering"
    pending_report_count: int = 0
    active_target_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.health_state not in ALLOWED_HEALTH_STATES:
            raise HeartbeatValidationError(
                f"Invalid health_state {self.health_state!r}; expected one of {sorted(ALLOWED_HEALTH_STATES)}."
            )
        if (
            isinstance(self.pending_report_count, bool)
            or not isinstance(self.pending_report_count, int)
            or not (0 <= self.pending_report_count <= MAX_PENDING_REPORT_COUNT)
        ):
            raise HeartbeatValidationError(
                f"pending_report_count must be an integer in 0..{MAX_PENDING_REPORT_COUNT}."
            )
        if len(self.active_target_ids) > MAX_ACTIVE_TARGET_IDS:
            raise HeartbeatValidationError(
                f"active_target_ids exceeds maximum length {MAX_ACTIVE_TARGET_IDS}."
            )
        normalized: list[str] = []
        seen: set[str] = set()
        for raw_id in self.active_target_ids:
            uid = _validate_uuidv4_str(raw_id)
            if uid in seen:
                raise HeartbeatValidationError(f"Duplicate target ID in active_target_ids: {uid}")
            seen.add(uid)
            normalized.append(uid)
        object.__setattr__(self, "active_target_ids", tuple(normalized))

    def to_json_bytes(self) -> bytes:
        return json.dumps(
            {
                "health_state": self.health_state,
                "pending_report_count": self.pending_report_count,
                "active_target_ids": list(self.active_target_ids),
            },
            separators=(",", ":"),
        ).encode("utf-8")


@dataclass(frozen=True, slots=True)
class HeartbeatAck:
    """Validated backend ``AgentHeartbeatResponse``."""

    device_id: str
    last_heartbeat_at: str
    health_state: HealthState
    pending_report_count: int
    active_target_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class HeartbeatWorkerStatus:
    """Thread-safe non-secret snapshot of heartbeat worker state."""

    health_state: HealthState
    last_success_at: str | None
    last_error_code: str | None
    consecutive_failures: int
    needs_attention: bool
    stopped_on_auth_failure: bool
    shutdown_timed_out: bool


def default_heartbeat_payload_provider() -> HeartbeatPayload:
    """Default provider reports ``recovering`` until monitoring & reconciliation exist."""
    return HeartbeatPayload(health_state="recovering", pending_report_count=0, active_target_ids=())


class HeartbeatWorker:
    """Single-thread, non-overlapping heartbeat scheduler with bounded backoff."""

    def __init__(
        self,
        *,
        sender: Callable[[DeviceCredential, HeartbeatPayload], HeartbeatAck],
        credential: DeviceCredential,
        payload_provider: Callable[[], HeartbeatPayload] = default_heartbeat_payload_provider,
        interval_seconds: float = DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
        backoff_base_seconds: float = DEFAULT_BACKOFF_BASE_SECONDS,
        backoff_max_seconds: float = DEFAULT_BACKOFF_MAX_SECONDS,
        logger: logging.Logger | None = None,
        send_immediately: bool = False,
    ) -> None:
        if interval_seconds <= 0 or backoff_base_seconds <= 0 or backoff_max_seconds < backoff_base_seconds:
            raise ValueError("Invalid heartbeat interval/backoff settings.")
        self._sender = sender
        self._credential = credential
        self._payload_provider = payload_provider
        self._interval_seconds = float(interval_seconds)
        self._backoff_base_seconds = float(backoff_base_seconds)
        self._backoff_max_seconds = float(backoff_max_seconds)
        self._logger = logger
        self._send_immediately = send_immediately

        self._stop_event = threading.Event()
        self._in_flight_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._thread: threading.Thread | None = None

        self._health_state: HealthState = "recovering"
        self._last_success_at: str | None = None
        self._last_error_code: str | None = None
        self._consecutive_failures = 0
        self._stopped_on_auth_failure = False
        self._shutdown_timed_out = False

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def status(self) -> HeartbeatWorkerStatus:
        with self._state_lock:
            return HeartbeatWorkerStatus(
                health_state=self._health_state,
                last_success_at=self._last_success_at,
                last_error_code=self._last_error_code,
                consecutive_failures=self._consecutive_failures,
                needs_attention=self._health_state == "needs_attention",
                stopped_on_auth_failure=self._stopped_on_auth_failure,
                shutdown_timed_out=self._shutdown_timed_out,
            )

    def _compute_backoff_seconds(self, failures: int) -> float:
        exponent = min(max(failures - 1, 0), 8)
        return min(self._backoff_base_seconds * (2**exponent), self._backoff_max_seconds)

    def send_once(self) -> tuple[bool, float]:
        """Attempt one non-overlapping heartbeat; return ``(stop_worker, next_wait_seconds)``."""
        if not self._in_flight_lock.acquire(blocking=False):
            return False, self._interval_seconds
        try:
            payload = self._payload_provider()
            ack = self._sender(self._credential, payload)
            with self._state_lock:
                self._health_state = ack.health_state
                self._last_success_at = ack.last_heartbeat_at
                self._last_error_code = None
                self._consecutive_failures = 0
            if self._logger is not None:
                self._logger.info(
                    "event=heartbeat_acknowledged health_state=%s pending_reports=%d",
                    ack.health_state,
                    ack.pending_report_count,
                )
            return False, self._interval_seconds
        except (DeviceRevokedError, AuthenticationError) as exc:
            error_code = exc.error_code or f"HTTP_{exc.status_code}"
            with self._state_lock:
                self._health_state = "needs_attention"
                self._last_error_code = error_code
                self._consecutive_failures += 1
                self._stopped_on_auth_failure = True
            if self._logger is not None:
                self._logger.error(
                    "event=heartbeat_auth_failed health_state=needs_attention error_code=%s",
                    error_code,
                )
            return True, self._backoff_max_seconds
        except (NetworkError, HeartbeatValidationError, Exception) as exc:
            with self._state_lock:
                self._consecutive_failures += 1
                failures = self._consecutive_failures
                self._last_error_code = type(exc).__name__
            wait_s = self._compute_backoff_seconds(failures)
            if self._logger is not None:
                self._logger.warning(
                    "event=heartbeat_failed error_type=%s consecutive_failures=%d retry_in_s=%.1f",
                    type(exc).__name__,
                    failures,
                    wait_s,
                )
            return False, wait_s
        finally:
            self._in_flight_lock.release()

    def _run_loop(self) -> None:
        wait_seconds = 0.0 if self._send_immediately else self._interval_seconds
        while not self._stop_event.wait(timeout=wait_seconds):
            should_stop, wait_seconds = self.send_once()
            if should_stop:
                return

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="tymora-heartbeat",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> bool:
        """Signal shutdown and wait up to ``timeout`` seconds.

        Returns ``True`` if the worker thread terminated cleanly, or ``False`` if it
        is still alive (never silently claims clean shutdown while a request is in flight).
        """
        self._stop_event.set()
        thread = self._thread
        if thread is None:
            return True
        thread.join(timeout=timeout)
        if thread.is_alive():
            with self._state_lock:
                self._shutdown_timed_out = True
            if self._logger is not None:
                self._logger.warning(
                    "event=heartbeat_stop_timeout timeout_s=%.2f thread_alive=true",
                    timeout,
                )
            return False
        self._thread = None
        with self._state_lock:
            self._shutdown_timed_out = False
        return True
