"""One-time agent enrollment endpoint (Stage 3.3 PR C — T2 / D7)."""

from collections import OrderedDict, deque
import threading
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import Engine

from app.core.config import get_settings
from app.core.crypto import CryptoOperationError, hash_enrollment_token
from app.core.exceptions import TymoraError
from app.database.dependencies import get_db_engine
from app.schemas.enforcement import EnrollmentRedeemRequest, EnrollmentRedeemResponse
from app.services import device_service

router = APIRouter(prefix="/agent/enrollments", tags=["agent"])

_RATE_LIMIT_WINDOW_SECONDS = 60.0
_RATE_LIMIT_MAX_ATTEMPTS = 10
_SOURCE_MAX_BUCKETS = 1024
_TOKEN_MAX_BUCKETS = 4096


class TooManyRequestsError(TymoraError):
    """HTTP 429 error raised when enrollment redemption attempts exceed rate limits."""

    def __init__(self, message: str = "Too many enrollment attempts. Please retry later.") -> None:
        super().__init__(code="RATE_LIMITED", message=message, status_code=429)


class _SlidingWindowRateLimiter:
    """Thread-safe bounded sliding-window rate limiter with expired-bucket pruning."""

    def __init__(
        self,
        *,
        max_attempts: int,
        window_seconds: float,
        max_buckets: int,
    ) -> None:
        self._max_attempts = max_attempts
        self._window_seconds = window_seconds
        self._max_buckets = max_buckets
        self._lock = threading.Lock()
        self._buckets: OrderedDict[str, deque[float]] = OrderedDict()
        self._last_prune = time.monotonic()

    def _prune_expired_locked(self, now: float) -> None:
        cutoff = now - self._window_seconds
        expired_keys: list[str] = []
        for bucket_key, dq in self._buckets.items():
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if not dq:
                expired_keys.append(bucket_key)
        for bucket_key in expired_keys:
            del self._buckets[bucket_key]
        self._last_prune = now

    def check_and_record(self, key: str) -> None:
        now = time.monotonic()
        cutoff = now - self._window_seconds
        with self._lock:
            if (
                len(self._buckets) >= self._max_buckets
                or (now - self._last_prune) >= self._window_seconds
            ):
                self._prune_expired_locked(now)

            dq = self._buckets.get(key)
            if dq is not None:
                while dq and dq[0] <= cutoff:
                    dq.popleft()
                if not dq:
                    del self._buckets[key]
                    dq = None
                else:
                    self._buckets.move_to_end(key)

            if dq is not None and len(dq) >= self._max_attempts:
                raise TooManyRequestsError()

            if dq is None:
                while len(self._buckets) >= self._max_buckets:
                    self._buckets.popitem(last=False)
                dq = deque()
                self._buckets[key] = dq
            dq.append(now)

    @property
    def bucket_count(self) -> int:
        with self._lock:
            return len(self._buckets)

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()
            self._last_prune = time.monotonic()


# Separate bounded limiters prevent unique invalid-token flooding from evicting src: buckets.
enrollment_source_limiter = _SlidingWindowRateLimiter(
    max_attempts=_RATE_LIMIT_MAX_ATTEMPTS,
    window_seconds=_RATE_LIMIT_WINDOW_SECONDS,
    max_buckets=_SOURCE_MAX_BUCKETS,
)
enrollment_token_limiter = _SlidingWindowRateLimiter(
    max_attempts=_RATE_LIMIT_MAX_ATTEMPTS,
    window_seconds=_RATE_LIMIT_WINDOW_SECONDS,
    max_buckets=_TOKEN_MAX_BUCKETS,
)


def reset_enrollment_rate_limiters() -> None:
    """Clear both source and token rate-limiter buckets (used by test fixtures)."""
    enrollment_source_limiter.reset()
    enrollment_token_limiter.reset()


@router.post(
    "",
    response_model=EnrollmentRedeemResponse,
    status_code=status.HTTP_201_CREATED,
)
def redeem_enrollment(
    payload: EnrollmentRedeemRequest,
    request: Request,
    response: Response,
    engine: Annotated[Engine, Depends(get_db_engine)],
) -> EnrollmentRedeemResponse:
    """Redeem a one-time enrollment token under BEGIN IMMEDIATE (D7).

    No Idempotency-Key is required, no device HMAC auth applies, responses are
    never cached in idempotency_records, and the plaintext HMAC secret is
    returned exclusively in this initial HTTP 201 response.
    """
    client_host = request.client.host if request.client else "unknown"
    enrollment_source_limiter.check_and_record(f"src:{client_host}")
    try:
        verifier = hash_enrollment_token(payload.enrollment_token)
        enrollment_token_limiter.check_and_record(f"tok:{verifier}")
    except CryptoOperationError:
        pass

    app_settings = getattr(request.app.state, "settings", None) or get_settings()
    crypto_context = getattr(request.app.state, "crypto_context", None)
    result = device_service.redeem_enrollment_token(
        engine,
        crypto_context=crypto_context,
        enrollment_token=payload.enrollment_token,
        display_name=payload.display_name,
        max_active_devices=app_settings.max_active_enforcement_devices,
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return EnrollmentRedeemResponse(
        device_id=result.device_id,
        display_name=result.display_name,
        status=result.status,
        replaced_device_id=result.replaced_device_id,
        hmac_secret=result.hmac_secret,
        created_at=result.created_at,
    )
