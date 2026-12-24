"""One-time agent enrollment endpoint (Stage 3.3 PR C — T2 / D7)."""

from collections import defaultdict, deque
import threading
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import Engine

from app.core.crypto import CryptoOperationError, hash_enrollment_token
from app.core.exceptions import TymoraError
from app.database.dependencies import get_db_engine
from app.schemas.enforcement import EnrollmentRedeemRequest, EnrollmentRedeemResponse
from app.services import device_service

router = APIRouter(prefix="/agent/enrollments", tags=["agent"])

_RATE_LIMIT_WINDOW_SECONDS = 60.0
_RATE_LIMIT_MAX_ATTEMPTS = 10


class TooManyRequestsError(TymoraError):
    """HTTP 429 error raised when enrollment redemption attempts exceed rate limits."""

    def __init__(self, message: str = "Too many enrollment attempts. Please retry later.") -> None:
        super().__init__(code="RATE_LIMITED", message=message, status_code=429)


class _SlidingWindowRateLimiter:
    """Thread-safe in-process sliding-window rate limiter keyed by source IP and verifier."""

    def __init__(self, *, max_attempts: int, window_seconds: float) -> None:
        self._max_attempts = max_attempts
        self._window_seconds = window_seconds
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def check_and_record(self, key: str) -> None:
        now = time.monotonic()
        cutoff = now - self._window_seconds
        with self._lock:
            dq = self._buckets[key]
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= self._max_attempts:
                raise TooManyRequestsError()
            dq.append(now)

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


enrollment_rate_limiter = _SlidingWindowRateLimiter(
    max_attempts=_RATE_LIMIT_MAX_ATTEMPTS,
    window_seconds=_RATE_LIMIT_WINDOW_SECONDS,
)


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
    enrollment_rate_limiter.check_and_record(f"src:{client_host}")
    try:
        verifier = hash_enrollment_token(payload.enrollment_token)
        enrollment_rate_limiter.check_and_record(f"tok:{verifier}")
    except CryptoOperationError:
        pass

    crypto_context = getattr(request.app.state, "crypto_context", None)
    result = device_service.redeem_enrollment_token(
        engine,
        crypto_context=crypto_context,
        enrollment_token=payload.enrollment_token,
        display_name=payload.display_name,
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
