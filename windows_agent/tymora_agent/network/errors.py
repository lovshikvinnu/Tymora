"""Typed errors for the standalone Windows agent backend client (Slice I)."""

from __future__ import annotations


class NetworkError(RuntimeError):
    """Base error for agent HTTP client operations (messages never contain secrets)."""


class InvalidBackendUrlError(NetworkError):
    """Raised when the configured backend base URL violates TLS/loopback/syntax policy."""


class TransportError(NetworkError):
    """Raised on socket, DNS, TLS, timeout, or connection errors."""


class RedirectRejectedError(NetworkError):
    """Raised when the backend responds with a 3xx redirect (never followed automatically)."""


class ResponseTooLargeError(NetworkError):
    """Raised when an HTTP response body exceeds the configured byte limit."""


class MalformedResponseError(NetworkError):
    """Raised when response Content-Type or JSON schema fails strict validation."""


class HttpStatusError(NetworkError):
    """Raised for unexpected non-2xx HTTP responses."""

    def __init__(self, status_code: int, *, error_code: str | None = None, message: str | None = None) -> None:
        self.status_code = status_code
        self.error_code = error_code
        detail = f"HTTP {status_code}"
        if error_code:
            detail += f" ({error_code})"
        if message:
            detail += f": {message}"
        super().__init__(detail)


class AuthenticationError(HttpStatusError):
    """Raised on HTTP 401 authentication failure."""


class DeviceRevokedError(HttpStatusError):
    """Raised when the backend indicates this device credential has been revoked."""


class EnrollmentError(NetworkError):
    """Raised when enrollment token redemption fails cleanly (non-ambiguous)."""


class AmbiguousEnrollmentError(EnrollmentError):
    """Raised when an enrollment request times out or fails ambiguously.

    NEVER retry the same single-use enrollment token. Recover using the owner CLI
    (inspect token_id -> redeemed_device_id, revoke if redeemed, issue fresh token).
    """


class HeartbeatValidationError(ValueError):
    """Raised when a heartbeat payload fails strict privacy-minimal schema validation."""
