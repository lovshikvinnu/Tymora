"""Standard-library HTTP/HTTPS backend client enforcing TLS, no redirects, and ADR-018 HMAC."""

from __future__ import annotations

from dataclasses import dataclass
import http.client
import json
import ssl
from typing import Any, Callable
from urllib.parse import urlsplit
from uuid import UUID

from tymora_agent.network.errors import (
    AmbiguousEnrollmentError,
    AuthenticationError,
    DeviceRevokedError,
    EnrollmentError,
    HttpStatusError,
    InvalidBackendUrlError,
    MalformedResponseError,
    RedirectRejectedError,
    ResponseTooLargeError,
    TransportError,
)
from tymora_agent.network.heartbeat import ALLOWED_HEALTH_STATES, HeartbeatAck, HeartbeatPayload
from tymora_agent.network.hmac_auth import HmacAuthError, decode_device_secret, sign_request
from tymora_agent.security.credential_store import CredentialStore, DeviceCredential
from tymora_agent.security.jcs import JCSSerializationError, loads_json_strict

DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_RESPONSE_BYTES = 1024 * 1024  # 1 MiB
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
ENROLLMENT_PATH = "/api/v1/agent/enrollments"
HEARTBEAT_PATH = "/api/v1/agent/heartbeat"
AGENT_STATE_PATH = "/api/v1/agent/state"
AGENT_PREFERENCES_PATH = "/api/v1/agent/enforcement-preferences"
AGENT_LEASE_REPORT_TEMPLATE = "/api/v1/agent/leases/{lease_id}/report"


@dataclass(frozen=True, slots=True)
class ParsedBaseUrl:
    scheme: str
    host: str
    port: int
    base_path: str


@dataclass(frozen=True, slots=True)
class RawHttpResponse:
    status_code: int
    headers: dict[str, str]
    body: bytes


@dataclass(frozen=True, slots=True)
class EnrollmentResult:
    """Strictly non-secret enrollment outcome returned after DPAPI persistence succeeds."""

    device_id: str
    display_name: str
    status: str
    replaced_device_id: str | None
    created_at: str


TransportCallable = Callable[
    [ParsedBaseUrl, str, bytes, dict[str, str], bytes, float, int],
    RawHttpResponse,
]


def validate_backend_base_url(base_url: str) -> ParsedBaseUrl:
    """Validate backend URL: HTTPS required for non-loopback; HTTP allowed only for loopback."""
    if not isinstance(base_url, str) or not base_url.strip():
        raise InvalidBackendUrlError("Backend base URL must be a non-empty string.")
    raw = base_url.strip()
    if any(ord(ch) < 32 for ch in raw):
        raise InvalidBackendUrlError("Backend base URL must not contain control characters.")
    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise InvalidBackendUrlError(f"Unsupported URL scheme {parts.scheme!r}; expected http or https.")
    if parts.username or parts.password:
        raise InvalidBackendUrlError("Backend base URL must not contain userinfo credentials.")
    if parts.query or parts.fragment:
        raise InvalidBackendUrlError("Backend base URL must not contain query or fragment components.")
    if parts.path not in ("", "/"):
        raise InvalidBackendUrlError(
            "Backend base URL must not include a path prefix; use origin only (e.g. https://hub.example.com)."
        )
    host = parts.hostname
    if not host:
        raise InvalidBackendUrlError("Backend base URL is missing a hostname.")
    if scheme == "http" and host.lower() not in _LOOPBACK_HOSTS:
        raise InvalidBackendUrlError(
            f"Plain HTTP is forbidden for non-loopback host {host!r}; use HTTPS."
        )
    try:
        port = parts.port if parts.port is not None else (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise InvalidBackendUrlError("Invalid port in backend base URL.") from exc
    if not (1 <= port <= 65535):
        raise InvalidBackendUrlError("Backend port out of range.")
    return ParsedBaseUrl(scheme=scheme, host=host, port=port, base_path="")


def _stdlib_transport(
    base: ParsedBaseUrl,
    method: str,
    raw_path_and_query: bytes,
    headers: dict[str, str],
    body: bytes,
    timeout_seconds: float,
    max_response_bytes: int,
) -> RawHttpResponse:
    """Execute one HTTP/HTTPS request with normal TLS verification and zero redirects."""
    conn: http.client.HTTPConnection | None = None
    try:
        if base.scheme == "https":
            ssl_ctx = ssl.create_default_context()
            conn = http.client.HTTPSConnection(
                base.host,
                base.port,
                timeout=timeout_seconds,
                context=ssl_ctx,
            )
        else:
            conn = http.client.HTTPConnection(
                base.host,
                base.port,
                timeout=timeout_seconds,
            )
        target = raw_path_and_query.decode("ascii")
        conn.request(method.upper(), target, body=body if body else None, headers=headers)
        resp = conn.getresponse()
        raw_headers = {k.lower(): v for k, v in resp.getheaders()}
        # Read bounded response (+1 sentinel byte to detect overflow without unbounded buffering).
        data = resp.read(max_response_bytes + 1)
        if len(data) > max_response_bytes:
            raise ResponseTooLargeError(
                f"Backend response exceeded maximum allowed size of {max_response_bytes} bytes."
            )
        return RawHttpResponse(status_code=int(resp.status), headers=raw_headers, body=data)
    except (ResponseTooLargeError, RedirectRejectedError):
        raise
    except (OSError, http.client.HTTPException, ssl.SSLError, UnicodeDecodeError) as exc:
        raise TransportError(f"Backend transport failed: {type(exc).__name__}.") from exc
    finally:
        if conn is not None:
            conn.close()


def _parse_json_object(resp: RawHttpResponse) -> dict[str, Any]:
    content_type = resp.headers.get("content-type", "")
    if "application/json" not in content_type.lower():
        raise MalformedResponseError(
            f"Expected application/json response, got {content_type!r}."
        )
    try:
        parsed = loads_json_strict(resp.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, JCSSerializationError) as exc:
        raise MalformedResponseError(
            f"Backend response is not valid unambiguous UTF-8 JSON ({type(exc).__name__})."
        ) from exc
    if not isinstance(parsed, dict):
        raise MalformedResponseError("Backend JSON response must be an object.")
    return parsed


def _extract_error_info(resp: RawHttpResponse) -> tuple[str | None, str | None]:
    try:
        obj = _parse_json_object(resp)
    except MalformedResponseError:
        return None, None
    err = obj.get("error")
    if isinstance(err, dict):
        code = err.get("code")
        msg = err.get("message")
        return (code if isinstance(code, str) else None, msg if isinstance(msg, str) else None)
    return None, None


def _validate_uuidv4_field(value: Any, field_name: str) -> str:
    if not isinstance(value, str):
        raise MalformedResponseError(f"Response field {field_name!r} must be a UUIDv4 string.")
    try:
        parsed = UUID(value)
    except ValueError as exc:
        raise MalformedResponseError(f"Response field {field_name!r} is not a valid UUID.") from exc
    if parsed.version != 4:
        raise MalformedResponseError(f"Response field {field_name!r} must be a UUIDv4.")
    return str(parsed)


class BackendHttpClient:
    """Standard-library Tymora backend client enforcing TLS, no redirects, and ADR-018 HMAC."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        transport: TransportCallable | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        if max_response_bytes < 1024:
            raise ValueError("max_response_bytes must be >= 1024.")
        self._base = validate_backend_base_url(base_url)
        self._timeout_seconds = float(timeout_seconds)
        self._max_response_bytes = int(max_response_bytes)
        self._transport: TransportCallable = transport if transport is not None else _stdlib_transport

    @property
    def base_url(self) -> ParsedBaseUrl:
        return self._base

    def _join_raw_path(self, raw_path_and_query: bytes) -> bytes:
        if not raw_path_and_query.startswith(b"/"):
            raise ValueError("raw_path_and_query must start with b'/'.")
        if not self._base.base_path:
            return raw_path_and_query
        return self._base.base_path.encode("ascii") + raw_path_and_query

    def _send_raw(
        self,
        *,
        method: str,
        raw_path_and_query: bytes,
        headers: dict[str, str],
        body: bytes,
    ) -> RawHttpResponse:
        resp = self._transport(
            self._base,
            method.upper(),
            raw_path_and_query,
            headers,
            body,
            self._timeout_seconds,
            self._max_response_bytes,
        )
        if 300 <= resp.status_code < 400:
            raise RedirectRejectedError(
                f"Backend returned HTTP {resp.status_code} redirect; redirects are never followed."
            )
        return resp

    def redeem_enrollment(
        self,
        *,
        enrollment_token: str,
        display_name: str,
        credential_store: CredentialStore,
    ) -> EnrollmentResult:
        """Redeem a single-use enrollment token (D7) and persist the DPAPI credential immediately.

        No Idempotency-Key, no HMAC headers, no automatic retries after ambiguous failure.
        """
        if not isinstance(enrollment_token, str) or not enrollment_token or enrollment_token != enrollment_token.strip():
            raise EnrollmentError("enrollment_token must be non-empty without surrounding whitespace.")
        trimmed_name = display_name.strip() if isinstance(display_name, str) else ""
        if not (1 <= len(trimmed_name) <= 120):
            raise EnrollmentError("display_name must be 1 to 120 characters after trimming.")

        body = json.dumps(
            {
                "enrollment_token": enrollment_token,
                "display_name": trimmed_name,
            },
            separators=(",", ":"),
        ).encode("utf-8")
        headers = {
            "Host": self._host_header(),
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Content-Length": str(len(body)),
        }
        raw_path = self._join_raw_path(ENROLLMENT_PATH.encode("ascii"))

        try:
            resp = self._send_raw(
                method="POST",
                raw_path_and_query=raw_path,
                headers=headers,
                body=body,
            )
        except (TransportError, ResponseTooLargeError, RedirectRejectedError) as exc:
            raise AmbiguousEnrollmentError(
                "Enrollment request outcome is ambiguous; do NOT retry the same token. "
                "Inspect token_id via owner CLI to verify redemption status."
            ) from exc

        if 500 <= resp.status_code < 600:
            code, _msg = _extract_error_info(resp)
            raise AmbiguousEnrollmentError(
                f"Enrollment received HTTP {resp.status_code}"
                + (f" ({code})" if code else "")
                + "; token may have been consumed. Do NOT retry the same token. "
                "Inspect token_id via owner CLI to verify redemption status."
            )

        if resp.status_code != 201:
            code, msg = _extract_error_info(resp)
            raise HttpStatusError(resp.status_code, error_code=code, message=msg)

        # HTTP 201 means the server committed token redemption; any unusable response is AMBIGUOUS.
        try:
            data = _parse_json_object(resp)
            device_id = _validate_uuidv4_field(data.get("device_id"), "device_id")
            resp_name = data.get("display_name")
            if not isinstance(resp_name, str) or not (1 <= len(resp_name.strip()) <= 120):
                raise MalformedResponseError("Enrollment response display_name is invalid.")
            if data.get("status") != "active":
                raise MalformedResponseError("Enrollment response status must be 'active'.")
            replaced_raw = data.get("replaced_device_id")
            replaced_id = (
                _validate_uuidv4_field(replaced_raw, "replaced_device_id")
                if replaced_raw is not None
                else None
            )
            created_at = data.get("created_at")
            if not isinstance(created_at, str) or not created_at:
                raise MalformedResponseError("Enrollment response created_at is invalid.")
            raw_secret_b64 = data.get("hmac_secret")
            if not isinstance(raw_secret_b64, str):
                raise MalformedResponseError("Enrollment response hmac_secret is missing or invalid.")
            try:
                secret_bytes = decode_device_secret(raw_secret_b64)
            except HmacAuthError as exc:
                raise MalformedResponseError("Enrollment response hmac_secret failed validation.") from exc
        except MalformedResponseError as exc:
            raise AmbiguousEnrollmentError(
                "Enrollment returned HTTP 201 with an unusable response; the single-use token may "
                "already be consumed. Do NOT retry the same token. Recover using the owner CLI "
                "(inspect token_id -> redeemed_device_id, revoke if redeemed, issue fresh token)."
            ) from exc

        # Persist via Slice H DPAPI store immediately BEFORE returning or making any authenticated call.
        credential_store.save_credential(
            device_id=device_id,
            hmac_secret=secret_bytes,
            display_name=resp_name,
        )
        return EnrollmentResult(
            device_id=device_id,
            display_name=resp_name,
            status="active",
            replaced_device_id=replaced_id,
            created_at=created_at,
        )

    def send_authenticated(
        self,
        *,
        credential: DeviceCredential,
        method: str,
        raw_path_and_query: bytes,
        body: bytes = b"",
        timestamp: int | None = None,
        nonce_b64: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Sign and transmit one ADR-018 HMAC-authenticated request."""
        full_raw_path = self._join_raw_path(raw_path_and_query)
        auth_headers = sign_request(
            credential=credential,
            method=method,
            raw_path_and_query=full_raw_path,
            body=body,
            timestamp=timestamp,
            nonce_b64=nonce_b64,
        )
        headers: dict[str, str] = {
            "Host": self._host_header(),
            "Accept": "application/json",
            **auth_headers,
        }
        if idempotency_key is not None:
            if not isinstance(idempotency_key, str) or not idempotency_key.strip():
                raise ValueError("idempotency_key must be a non-empty string.")
            headers["Idempotency-Key"] = idempotency_key.strip()
        if body:
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(body))

        resp = self._send_raw(
            method=method,
            raw_path_and_query=full_raw_path,
            headers=headers,
            body=body,
        )
        if resp.status_code == 401:
            code, msg = _extract_error_info(resp)
            raise AuthenticationError(resp.status_code, error_code=code, message=msg)
        if resp.status_code == 403:
            code, msg = _extract_error_info(resp)
            if code == "DEVICE_REVOKED":
                raise DeviceRevokedError(resp.status_code, error_code=code, message=msg)
            raise HttpStatusError(resp.status_code, error_code=code, message=msg)
        if not (200 <= resp.status_code < 300):
            code, msg = _extract_error_info(resp)
            raise HttpStatusError(resp.status_code, error_code=code, message=msg)
        return _parse_json_object(resp)

    def send_heartbeat(
        self,
        credential: DeviceCredential,
        payload: HeartbeatPayload,
    ) -> HeartbeatAck:
        """Send one privacy-minimal authenticated heartbeat to ``POST /api/v1/agent/heartbeat``."""
        body = payload.to_json_bytes()
        data = self.send_authenticated(
            credential=credential,
            method="POST",
            raw_path_and_query=HEARTBEAT_PATH.encode("ascii"),
            body=body,
        )
        device_id = _validate_uuidv4_field(data.get("device_id"), "device_id")
        if device_id != credential.device_id:
            raise MalformedResponseError("Heartbeat response device_id does not match enrolled device.")
        last_hb = data.get("last_heartbeat_at")
        if not isinstance(last_hb, str) or not last_hb:
            raise MalformedResponseError("Heartbeat response last_heartbeat_at is invalid.")
        health = data.get("health_state")
        if health not in ALLOWED_HEALTH_STATES:
            raise MalformedResponseError("Heartbeat response health_state is invalid.")
        pending = data.get("pending_report_count")
        if isinstance(pending, bool) or not isinstance(pending, int) or pending < 0:
            raise MalformedResponseError("Heartbeat response pending_report_count is invalid.")
        raw_targets = data.get("active_target_ids")
        if not isinstance(raw_targets, list):
            raise MalformedResponseError("Heartbeat response active_target_ids must be a list.")
        targets = tuple(_validate_uuidv4_field(t, "active_target_ids") for t in raw_targets)
        return HeartbeatAck(
            device_id=device_id,
            last_heartbeat_at=last_hb,
            health_state=health,
            pending_report_count=pending,
            active_target_ids=targets,
        )

    def get_agent_state(self, credential: DeviceCredential) -> dict[str, Any]:
        """Fetch raw authenticated reconciliation snapshot from ``GET /api/v1/agent/state``."""
        return self.send_authenticated(
            credential=credential,
            method="GET",
            raw_path_and_query=AGENT_STATE_PATH.encode("ascii"),
        )

    def get_enforcement_preferences(self, credential: DeviceCredential) -> dict[str, Any]:
        """Fetch read-only synchronized UX preferences from ``GET /api/v1/agent/enforcement-preferences``."""
        return self.send_authenticated(
            credential=credential,
            method="GET",
            raw_path_and_query=AGENT_PREFERENCES_PATH.encode("ascii"),
        )

    def send_lease_report(
        self,
        credential: DeviceCredential,
        *,
        lease_id: str,
        request_body: bytes,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Transmit exact immutable report bytes to ``POST /api/v1/agent/leases/{lease_id}/report``."""
        parsed = UUID(lease_id)
        if parsed.version != 4 or str(parsed) != lease_id:
            raise ValueError("lease_id must be a canonical lowercase UUIDv4 string.")
        if not isinstance(request_body, (bytes, bytearray)) or not request_body:
            raise ValueError("request_body must be non-empty raw JSON bytes.")
        path = AGENT_LEASE_REPORT_TEMPLATE.format(lease_id=lease_id).encode("ascii")
        return self.send_authenticated(
            credential=credential,
            method="POST",
            raw_path_and_query=path,
            body=bytes(request_body),
            idempotency_key=idempotency_key,
        )

    def _host_header(self) -> str:
        host = f"[{self._base.host}]" if ":" in self._base.host else self._base.host
        default_port = 443 if self._base.scheme == "https" else 80
        return host if self._base.port == default_port else f"{host}:{self._base.port}"
