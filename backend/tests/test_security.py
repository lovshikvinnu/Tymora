"""Tests for health endpoint, deny-by-default HTTP method handling, CSRF security, and CORS."""

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.security import REQUIRED_CUSTOM_HEADER
from app.main import create_app


def _build_test_client(*, allow_trusted_local_services: bool = False) -> TestClient:
    settings = Settings(
        _env_file=None,
        env="test",
        allow_trusted_local_services=allow_trusted_local_services,
    )
    app = create_app(settings)

    @app.api_route("/api/v1/_security-probe", methods=["POST", "PUT", "PATCH", "DELETE"])
    def _security_probe() -> dict[str, bool]:
        return {"accepted": True}

    return TestClient(app, base_url="http://127.0.0.1:8000")


class TestSafeMethodsAndHostValidation:
    def test_every_safe_method_succeeds_with_valid_host(self) -> None:
        client = _build_test_client()

        get_resp = client.get("/api/v1/health", headers={"Host": "127.0.0.1:8000"})
        assert get_resp.status_code == 200
        assert get_resp.json() == {"status": "ok", "service": "tymora", "version": "0.1.0"}

        head_resp = client.head("/api/v1/health", headers={"Host": "127.0.0.1:8000"})
        assert head_resp.status_code == 200

        options_resp = client.options(
            "/api/v1/_security-probe",
            headers={
                "Host": "127.0.0.1:8000",
                "Origin": "http://127.0.0.1:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": REQUIRED_CUSTOM_HEADER,
            },
        )
        assert options_resp.status_code == 200
        assert options_resp.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173"

    def test_invalid_host_rejected_with_403_across_methods(self) -> None:
        client = _build_test_client()
        for method in ("GET", "HEAD", "OPTIONS", "POST"):
            resp = client.request(
                method,
                "/api/v1/health" if method in {"GET", "HEAD"} else "/api/v1/_security-probe",
                headers={
                    "Host": "evil.example:8000",
                    "Origin": "http://127.0.0.1:5173",
                    REQUIRED_CUSTOM_HEADER: "1",
                },
            )
            assert resp.status_code == 403
            if method != "HEAD":
                assert resp.json()["error"]["code"] == "INVALID_HOST"


class TestMutatingAndUnknownMethods:
    @pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
    def test_valid_browser_mutating_methods_accepted(self, method: str) -> None:
        client = _build_test_client()
        response = client.request(
            method,
            "/api/v1/_security-probe",
            headers={
                "Host": "127.0.0.1:8000",
                "Origin": "http://127.0.0.1:5173",
                "Sec-Fetch-Site": "same-origin",
                REQUIRED_CUSTOM_HEADER: "1",
            },
        )
        assert response.status_code == 200
        assert response.json() == {"accepted": True}

    @pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
    def test_mutating_methods_require_custom_header(self, method: str) -> None:
        client = _build_test_client()
        response = client.request(
            method,
            "/api/v1/_security-probe",
            headers={
                "Host": "127.0.0.1:8000",
                "Origin": "http://127.0.0.1:5173",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "CSRF_FAILED"

    @pytest.mark.parametrize("unknown_method", ["PROPFIND", "CUSTOM", "TRACE"])
    def test_unknown_method_enforces_security_first_then_returns_405(
        self, unknown_method: str
    ) -> None:
        client = _build_test_client()

        # Deny-by-default: missing CSRF header is rejected with 403 even for unknown methods
        unprotected = client.request(
            unknown_method,
            "/api/v1/_security-probe",
            headers={
                "Host": "127.0.0.1:8000",
                "Origin": "http://127.0.0.1:5173",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        assert unprotected.status_code == 403
        assert unprotected.json()["error"]["code"] == "CSRF_FAILED"

        # With valid security headers, unsupported method returns 405 Method Not Allowed
        unsupported = client.request(
            unknown_method,
            "/api/v1/_security-probe",
            headers={
                "Host": "127.0.0.1:8000",
                "Origin": "http://127.0.0.1:5173",
                "Sec-Fetch-Site": "same-origin",
                REQUIRED_CUSTOM_HEADER: "1",
            },
        )
        assert unsupported.status_code == 405
        assert unsupported.json()["error"]["code"] == "METHOD_NOT_ALLOWED"
        assert "Allow" in unsupported.headers


class TestBrowserCSRFAndCORS:
    def test_missing_origin_rejected_with_403(self) -> None:
        client = _build_test_client()
        # Browser metadata present without Origin or Referer
        response = client.post(
            "/api/v1/_security-probe",
            headers={
                "Host": "127.0.0.1:8000",
                "Sec-Fetch-Site": "same-origin",
                REQUIRED_CUSTOM_HEADER: "1",
            },
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"

    def test_invalid_origin_rejected_with_403(self) -> None:
        client = _build_test_client()
        response = client.post(
            "/api/v1/_security-probe",
            headers={
                "Host": "127.0.0.1:8000",
                "Origin": "https://attacker.example",
                "Sec-Fetch-Site": "same-origin",
                REQUIRED_CUSTOM_HEADER: "1",
            },
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"

    @pytest.mark.parametrize("bad_site", ["cross-site", "none"])
    def test_cross_site_sec_fetch_site_rejected_with_403(self, bad_site: str) -> None:
        client = _build_test_client()
        response = client.post(
            "/api/v1/_security-probe",
            headers={
                "Host": "127.0.0.1:8000",
                "Origin": "http://127.0.0.1:5173",
                "Sec-Fetch-Site": bad_site,
                REQUIRED_CUSTOM_HEADER: "1",
            },
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "CSRF_FAILED"

    def test_allowed_cors_origin_preflight_and_response(self) -> None:
        client = _build_test_client()
        preflight = client.options(
            "/api/v1/_security-probe",
            headers={
                "Host": "127.0.0.1:8000",
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": REQUIRED_CUSTOM_HEADER,
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers.get("access-control-allow-origin") == "http://localhost:5173"

        get_resp = client.get(
            "/api/v1/health",
            headers={"Host": "127.0.0.1:8000", "Origin": "http://localhost:5173"},
        )
        assert get_resp.status_code == 200
        assert get_resp.headers.get("access-control-allow-origin") == "http://localhost:5173"

    def test_rejected_cors_origin_preflight_and_response(self) -> None:
        client = _build_test_client()
        preflight = client.options(
            "/api/v1/_security-probe",
            headers={
                "Host": "127.0.0.1:8000",
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert preflight.status_code == 400
        assert "access-control-allow-origin" not in preflight.headers

        get_resp = client.get(
            "/api/v1/health",
            headers={"Host": "127.0.0.1:8000", "Origin": "https://evil.example"},
        )
        assert "access-control-allow-origin" not in get_resp.headers


class TestNonBrowserServiceRequests:
    def test_safe_non_browser_health_check_succeeds(self) -> None:
        client = _build_test_client(allow_trusted_local_services=False)
        response = client.get("/api/v1/health", headers={"Host": "127.0.0.1:8000"})
        assert response.status_code == 200

    def test_non_browser_mutation_rejected_in_v01_default_mode(self) -> None:
        client = _build_test_client(allow_trusted_local_services=False)
        response = client.post(
            "/api/v1/_security-probe",
            headers={"Host": "127.0.0.1:8000", REQUIRED_CUSTOM_HEADER: "1"},
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "LOCAL_SERVICE_NOT_ENABLED"

    def test_trusted_local_service_mode_allows_marked_non_browser_mutation(self) -> None:
        client = _build_test_client(allow_trusted_local_services=True)
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            allowed = client.request(
                method,
                "/api/v1/_security-probe",
                headers={"Host": "127.0.0.1:8000", REQUIRED_CUSTOM_HEADER: "local-agent"},
            )
            assert allowed.status_code == 200

        missing_header = client.post(
            "/api/v1/_security-probe",
            headers={"Host": "127.0.0.1:8000"},
        )
        assert missing_header.status_code == 403
        assert missing_header.json()["error"]["code"] == "CSRF_FAILED"

        unknown_method = client.request(
            "CUSTOM",
            "/api/v1/_security-probe",
            headers={"Host": "127.0.0.1:8000", REQUIRED_CUSTOM_HEADER: "local-agent"},
        )
        assert unknown_method.status_code == 405
        assert unknown_method.json()["error"]["code"] == "METHOD_NOT_ALLOWED"
