"""Unit tests for Slice I: backend URL policy, ADR-018 HMAC, HTTP client, enrollment, and heartbeat."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import threading
import time
from uuid import uuid4

import pytest

from tymora_agent.application import TymoraAgentApp
from tymora_agent.config import AgentConfig
from tymora_agent.lifecycle import AgentState
from tymora_agent.network import (
    AmbiguousEnrollmentError,
    AuthenticationError,
    BackendHttpClient,
    DeviceRevokedError,
    EMPTY_BODY_SHA256,
    EnrollmentError,
    HEADER_DEVICE_ID,
    HEADER_NONCE,
    HEADER_SIGNATURE,
    HEADER_TIMESTAMP,
    HeartbeatPayload,
    HeartbeatValidationError,
    HeartbeatWorker,
    HmacAuthError,
    HttpStatusError,
    InvalidBackendUrlError,
    MalformedResponseError,
    ParsedBaseUrl,
    RawHttpResponse,
    RedirectRejectedError,
    ResponseTooLargeError,
    TransportError,
    b64url_encode,
    build_canonical_message,
    compute_signature_hex,
    generate_nonce,
    sign_request,
    validate_backend_base_url,
)
from tymora_agent.platform.windows_instance import WindowsNamedMutexGuard
from tymora_agent.security import CredentialPersistenceError, CredentialStore, DeviceCredential, DpapiOperationError, DpapiProtector


class _StubDpapiApi:
    def __init__(self, *, fail_protect: bool = False) -> None:
        self.fail_protect = fail_protect

    def protect(self, plaintext: bytes, *, flags: int, description: str) -> bytes:
        if self.fail_protect:
            raise DpapiOperationError("protect boom")
        return b"STUB:" + bytes(b ^ 0x3C for b in plaintext)

    def unprotect(self, ciphertext: bytes, *, flags: int) -> bytes:
        return bytes(b ^ 0x3C for b in ciphertext[5:])


def _make_credential() -> DeviceCredential:
    return DeviceCredential(device_id=str(uuid4()), hmac_secret=os.urandom(32))


def test_validate_backend_base_url_policy() -> None:
    assert validate_backend_base_url("https://hub.example.com").scheme == "https"
    assert validate_backend_base_url("http://127.0.0.1:8000").port == 8000
    assert validate_backend_base_url("http://localhost:8000").host == "localhost"
    assert validate_backend_base_url("http://[::1]:8000").host == "::1"

    for bad in (
        "",
        "http://example.com:8000",  # non-loopback HTTP forbidden
        "ftp://127.0.0.1:8000",
        "https://user:pass@hub.example.com",
        "https://hub.example.com?foo=bar",
        "https://hub.example.com#frag",
        "https://hub.example.com/subpath",
        "https://hub.example.com\nX-Injected: 1",
    ):
        with pytest.raises(InvalidBackendUrlError):
            validate_backend_base_url(bad)


def test_hmac_canonicalization_vectors_empty_body_and_raw_query() -> None:
    cred = DeviceCredential(
        device_id="11111111-2222-4333-8444-555555555555",
        hmac_secret=bytes.fromhex("00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"),
    )
    nonce = b64url_encode(b"\x01" * 24)
    ts = 1766740000

    # GET empty body with exact raw percent-encoded path & query.
    raw_path = b"/api/v1/agent/state?foo=a%20b&z=1"
    msg_get = build_canonical_message(
        method="get",
        raw_path_and_query=raw_path,
        timestamp=ts,
        nonce_b64=nonce,
        body=b"",
    )
    assert msg_get == (
        b"GET\n/api/v1/agent/state?foo=a%20b&z=1\n1766740000\n"
        + nonce.encode("ascii")
        + b"\n"
        + EMPTY_BODY_SHA256.encode("ascii")
    )
    sig_get = compute_signature_hex(secret=cred.hmac_secret, message=msg_get)
    assert sig_get == hmac.new(cred.hmac_secret, msg_get, hashlib.sha256).hexdigest()
    assert len(sig_get) == 64 and sig_get == sig_get.lower()

    headers = sign_request(
        credential=cred,
        method="get",
        raw_path_and_query=raw_path,
        body=b"",
        timestamp=ts,
        nonce_b64=nonce,
    )
    assert set(headers.keys()) == {
        HEADER_DEVICE_ID,
        HEADER_TIMESTAMP,
        HEADER_NONCE,
        HEADER_SIGNATURE,
    }
    assert headers[HEADER_DEVICE_ID] == cred.device_id
    assert headers[HEADER_TIMESTAMP] == str(ts)
    assert headers[HEADER_NONCE] == nonce
    assert headers[HEADER_SIGNATURE] == sig_get

    # POST exact body hash.
    body = b'{"health_state":"recovering","pending_report_count":0,"active_target_ids":[]}'
    msg_post = build_canonical_message(
        method="POST",
        raw_path_and_query=b"/api/v1/agent/heartbeat",
        timestamp=ts,
        nonce_b64=nonce,
        body=body,
    )
    assert msg_post.endswith(hashlib.sha256(body).hexdigest().encode("ascii"))

    # Unique nonces generated on every call.
    n1, n2 = generate_nonce(), generate_nonce()
    assert n1 != n2 and "=" not in n1 and "=" not in n2

    # Reject CR/LF in path, non-ASCII method, bad nonce, boolean timestamp.
    with pytest.raises(HmacAuthError):
        build_canonical_message(method="GET", raw_path_and_query=b"/a\nb", timestamp=ts, nonce_b64=nonce, body=b"")
    with pytest.raises(HmacAuthError):
        build_canonical_message(method="GET", raw_path_and_query=b"/a", timestamp=True, nonce_b64=nonce, body=b"")  # type: ignore[arg-type]
    with pytest.raises(HmacAuthError):
        build_canonical_message(method="GET", raw_path_and_query=b"/a", timestamp=ts, nonce_b64="short", body=b"")


def test_http_client_redirects_response_size_and_malformed_json() -> None:
    cred = _make_credential()

    # 3xx redirect MUST be rejected without forwarding headers.
    def _redirect_transport(*_args):
        return RawHttpResponse(302, {"location": "https://evil.example/steal"}, b"")

    with pytest.raises(RedirectRejectedError):
        BackendHttpClient("http://127.0.0.1:8000", transport=_redirect_transport).send_authenticated(
            credential=cred, method="GET", raw_path_and_query=b"/api/v1/agent/state"
        )

    # Non-JSON content type rejected.
    def _html_transport(*_args):
        return RawHttpResponse(200, {"content-type": "text/html"}, b"<html></html>")

    with pytest.raises(MalformedResponseError):
        BackendHttpClient("http://127.0.0.1:8000", transport=_html_transport).send_authenticated(
            credential=cred, method="GET", raw_path_and_query=b"/api/v1/agent/state"
        )

    # Invalid JSON rejected.
    def _bad_json_transport(*_args):
        return RawHttpResponse(200, {"content-type": "application/json"}, b"{not json")

    with pytest.raises(MalformedResponseError):
        BackendHttpClient("http://127.0.0.1:8000", transport=_bad_json_transport).send_authenticated(
            credential=cred, method="GET", raw_path_and_query=b"/api/v1/agent/state"
        )

    # Response size overflow propagated cleanly.
    def _huge_transport(*_args):
        raise ResponseTooLargeError("too big")

    with pytest.raises(ResponseTooLargeError):
        BackendHttpClient("http://127.0.0.1:8000", transport=_huge_transport).send_authenticated(
            credential=cred, method="GET", raw_path_and_query=b"/api/v1/agent/state"
        )


def test_enrollment_no_auth_no_idempotency_no_retry_and_dpapi_failure(tmp_path: Path) -> None:
    calls: list[dict] = []
    device_id = str(uuid4())
    secret_bytes = os.urandom(32)
    secret_b64 = b64url_encode(secret_bytes)

    def _ok_transport(_base: ParsedBaseUrl, method: str, path: bytes, headers: dict[str, str], body: bytes, *_rest):
        calls.append({"method": method, "path": path, "headers": headers, "body": body})
        resp_body = json.dumps(
            {
                "device_id": device_id,
                "display_name": "My Windows PC",
                "status": "active",
                "replaced_device_id": None,
                "hmac_secret": secret_b64,
                "created_at": "2026-12-26T10:00:00Z",
            }
        ).encode("utf-8")
        return RawHttpResponse(201, {"content-type": "application/json", "cache-control": "no-store"}, resp_body)

    store = CredentialStore(
        tmp_path / "ok_agent",
        protector=DpapiProtector(api=_StubDpapiApi()),
        enforce_windows_acl=False,
    )
    client = BackendHttpClient("http://127.0.0.1:8000", transport=_ok_transport)
    result = client.redeem_enrollment(
        enrollment_token="tok-abc-123",
        display_name=" My Windows PC ",
        credential_store=store,
    )
    assert len(calls) == 1
    assert calls[0]["method"] == "POST"
    assert calls[0]["path"] == b"/api/v1/agent/enrollments"
    assert "Idempotency-Key" not in calls[0]["headers"]
    assert HEADER_SIGNATURE not in calls[0]["headers"]
    assert result.device_id == device_id
    assert not hasattr(result, "hmac_secret")
    # Credential persisted via Slice H store immediately.
    loaded = store.load_credential()
    assert loaded.device_id == device_id
    assert loaded.hmac_secret == secret_bytes

    # Ambiguous transport error -> raises AmbiguousEnrollmentError with EXACTLY ONE attempt (never retries!).
    amb_calls = 0

    def _timeout_transport(*_args):
        nonlocal amb_calls
        amb_calls += 1
        raise TransportError("timed out")

    with pytest.raises(AmbiguousEnrollmentError):
        BackendHttpClient("http://127.0.0.1:8000", transport=_timeout_transport).redeem_enrollment(
            enrollment_token="tok-once-only",
            display_name="PC",
            credential_store=store,
        )
    assert amb_calls == 1

    # DPAPI persistence failure after HTTP 201 -> CredentialPersistenceError with non-secret diagnostics.
    failing_store = CredentialStore(
        tmp_path / "fail_agent",
        protector=DpapiProtector(api=_StubDpapiApi(fail_protect=True)),
        enforce_windows_acl=False,
    )
    with pytest.raises(CredentialPersistenceError) as exc_info:
        client.redeem_enrollment(
            enrollment_token="tok-dpapi-fail",
            display_name="My Windows PC",
            credential_store=failing_store,
        )
    assert exc_info.value.device_id == device_id
    assert not failing_store.path.exists()

    # Invalid inputs rejected before sending any request.
    with pytest.raises(EnrollmentError):
        client.redeem_enrollment(enrollment_token=" ", display_name="PC", credential_store=store)


def test_heartbeat_payload_validation() -> None:
    ok = HeartbeatPayload(health_state="recovering", pending_report_count=0, active_target_ids=())
    assert json.loads(ok.to_json_bytes().decode("utf-8")) == {
        "health_state": "recovering",
        "pending_report_count": 0,
        "active_target_ids": [],
    }

    uid = str(uuid4())
    for kwargs in (
        dict(health_state="online"),
        dict(pending_report_count=-1),
        dict(pending_report_count=True),
        dict(pending_report_count=100001),
        dict(active_target_ids=(uid, uid)),
        dict(active_target_ids=("not-a-uuid",)),
        dict(active_target_ids=tuple(str(uuid4()) for _ in range(257))),
    ):
        with pytest.raises(HeartbeatValidationError):
            HeartbeatPayload(**kwargs)  # type: ignore[arg-type]


def test_heartbeat_worker_non_overlapping_backoff_revoked_and_lifecycle(tmp_path: Path) -> None:
    cred = _make_credential()
    attempts = 0
    in_flight = threading.Event()
    release_send = threading.Event()

    def _slow_sender(_cred, _payload):
        nonlocal attempts
        attempts += 1
        in_flight.set()
        release_send.wait(timeout=2.0)
        raise TransportError("offline")

    worker = HeartbeatWorker(
        sender=_slow_sender,
        credential=cred,
        interval_seconds=0.05,
        backoff_base_seconds=0.05,
        backoff_max_seconds=0.2,
    )
    t = threading.Thread(target=worker.send_once)
    t.start()
    assert in_flight.wait(timeout=1.0)
    # Overlapping send_once call is skipped immediately while one is in flight.
    worker.send_once()
    assert attempts == 1
    release_send.set()
    t.join(timeout=2.0)
    assert worker.status().consecutive_failures == 1
    assert worker.status().last_error_code == "TransportError"

    # Revoked device stops worker and sets needs_attention.
    def _revoked_sender(_cred, _payload):
        raise DeviceRevokedError(403, error_code="DEVICE_REVOKED", message="revoked")

    rev_worker = HeartbeatWorker(
        sender=_revoked_sender,
        credential=cred,
        interval_seconds=0.02,
        send_immediately=True,
    )
    rev_worker.start()
    time.sleep(0.15)
    rev_worker.stop(timeout=2.0)
    st = rev_worker.status()
    assert st.health_state == "needs_attention"
    assert st.needs_attention is True
    assert st.stopped_on_auth_failure is True
    assert st.last_error_code == "DEVICE_REVOKED"

    # AuthenticationError also sets needs_attention and stops worker cleanly.
    def _unauth_sender(_cred, _payload):
        raise AuthenticationError(401, error_code="INVALID_SIGNATURE", message="bad sig")

    auth_worker = HeartbeatWorker(
        sender=_unauth_sender,
        credential=cred,
        interval_seconds=0.02,
        send_immediately=True,
    )
    auth_worker.start()
    time.sleep(0.15)
    auth_worker.stop(timeout=2.0)
    assert auth_worker.status().needs_attention is True
    assert auth_worker.status().last_error_code == "INVALID_SIGNATURE"

    # Clean lifecycle integration with TymoraAgentApp.
    class _NoopMutexApi:
        def create_mutex(self, _name: str) -> tuple[int, int]:
            return (101, 0)

        def release_mutex(self, _h: int) -> bool:
            return True

        def close_handle(self, _h: int) -> bool:
            return True

    hb = HeartbeatWorker(sender=_unauth_sender, credential=cred, interval_seconds=60.0)
    cfg = AgentConfig.from_data_dir(tmp_path / "hb_app")
    app = TymoraAgentApp(
        cfg,
        instance_guard=WindowsNamedMutexGuard(cfg.mutex_name, api=_NoopMutexApi()),
        on_start=lambda _c, _l: hb.start(),
        on_stop=lambda _l: hb.stop(timeout=2.0),
    )
    stop_ev = threading.Event()
    stop_ev.set()
    assert app.run(stop_event=stop_ev) == 0
    assert app.state == AgentState.STOPPED


def test_enrollment_unusable_201_and_5xx_are_ambiguous_never_retried(tmp_path: Path) -> None:
    """PR #37 P1 fix: unusable HTTP 201 and HTTP 5xx outcomes raise AmbiguousEnrollmentError (1 attempt)."""
    store = CredentialStore(
        tmp_path / "amb_agent",
        protector=DpapiProtector(api=_StubDpapiApi()),
        enforce_windows_acl=False,
    )
    bad_responses = [
        RawHttpResponse(201, {"content-type": "text/html"}, b"<html>oops</html>"),
        RawHttpResponse(201, {"content-type": "application/json"}, b"{bad json"),
        RawHttpResponse(
            201,
            {"content-type": "application/json"},
            json.dumps({"device_id": str(uuid4()), "display_name": "PC", "status": "active", "created_at": "2026-12-26T10:00:00Z"}).encode("utf-8"),
        ),
        RawHttpResponse(500, {"content-type": "application/json"}, b'{"error":{"code":"INTERNAL_ERROR","message":"boom"}}'),
        RawHttpResponse(503, {"content-type": "text/plain"}, b"unavailable"),
    ]
    for resp in bad_responses:
        calls = 0

        def _transport(*_args, _resp=resp):
            nonlocal calls
            calls += 1
            return _resp

        with pytest.raises(AmbiguousEnrollmentError, match="Do NOT retry"):
            BackendHttpClient("http://127.0.0.1:8000", transport=_transport).redeem_enrollment(
                enrollment_token="tok-single-use",
                display_name="PC",
                credential_store=store,
            )
        assert calls == 1

    # Definitive 4xx rejection remains HttpStatusError (not AmbiguousEnrollmentError).
    def _conflict_transport(*_args):
        return RawHttpResponse(
            409,
            {"content-type": "application/json"},
            b'{"error":{"code":"DEVICE_LIMIT_REACHED","message":"limit"}}',
        )

    with pytest.raises(HttpStatusError) as exc_info:
        BackendHttpClient("http://127.0.0.1:8000", transport=_conflict_transport).redeem_enrollment(
            enrollment_token="tok-cap",
            display_name="PC",
            credential_store=store,
        )
    assert not isinstance(exc_info.value, AmbiguousEnrollmentError)
    assert exc_info.value.status_code == 409
    assert exc_info.value.error_code == "DEVICE_LIMIT_REACHED"


def test_heartbeat_stop_reports_timeout_when_sender_blocks() -> None:
    """PR #37 P2 fix: stop(timeout) returns False and marks shutdown_timed_out when thread is still running."""
    entered = threading.Event()
    release = threading.Event()

    def _blocking_sender(_cred, _payload):
        entered.set()
        release.wait(timeout=3.0)
        raise TransportError("slow")

    worker = HeartbeatWorker(
        sender=_blocking_sender,
        credential=_make_credential(),
        interval_seconds=0.05,
        send_immediately=True,
    )
    worker.start()
    assert entered.wait(timeout=1.0)
    assert worker.stop(timeout=0.05) is False
    assert worker.is_running is True
    assert worker.status().shutdown_timed_out is True

    # Once unblocked, thread exits cleanly and subsequent stop() returns True.
    release.set()
    assert worker.stop(timeout=2.0) is True
    assert worker.is_running is False
    assert worker.status().shutdown_timed_out is False


def test_real_loopback_socket_timeout_redirect_and_response_size() -> None:
    """Real TCP loopback tests covering stdlib transport timeout, redirect rejection, and response cap."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen_auth_on_target = []

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def do_GET(self):
            if self.path == "/api/v1/agent/state":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/stolen")
                self.end_headers()
            elif self.path == "/stolen":
                seen_auth_on_target.append(self.headers.get(HEADER_SIGNATURE))
                self.send_response(200)
                self.end_headers()
            elif self.path == "/slow":
                time.sleep(0.4)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")
            elif self.path == "/huge":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"x":"' + b"a" * 4096 + b'"}')

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        cred = _make_credential()
        client = BackendHttpClient(
            f"http://127.0.0.1:{port}",
            timeout_seconds=0.15,
            max_response_bytes=1024,
        )
        with pytest.raises(RedirectRejectedError):
            client.send_authenticated(credential=cred, method="GET", raw_path_and_query=b"/api/v1/agent/state")
        assert seen_auth_on_target == []

        with pytest.raises(TransportError):
            client.send_authenticated(credential=cred, method="GET", raw_path_and_query=b"/slow")

        with pytest.raises(ResponseTooLargeError):
            client.send_authenticated(credential=cred, method="GET", raw_path_and_query=b"/huge")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_http_client_rejects_duplicate_json_object_keys() -> None:
    cred = _make_credential()
    for raw in (
        b'{"status":"revoked","status":"active"}',
        b'{"device":{"status":"revoked","status":"active"}}',
        b'{"items":[{"id":1,"id":2}]}',
        b'{"x":NaN}',
    ):
        resp = RawHttpResponse(200, {"content-type": "application/json"}, raw)
        client = BackendHttpClient("https://hub.example.com", transport=lambda *_a, r=resp: r)
        with pytest.raises(MalformedResponseError, match="unambiguous"):
            client.send_authenticated(
                credential=cred,
                method="GET",
                raw_path_and_query=b"/api/v1/agent/state",
            )
