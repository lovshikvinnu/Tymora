"""Tests for health endpoint, Host/Origin/Sec-Fetch-Site/CSRF security, and CORS."""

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

    @app.post("/api/v1/_security-probe")
    def _security_probe() -> dict[str, bool]:
        return {"accepted": True}

    return TestClient(app, base_url="http://127.0.0.1:8000")


class TestHealthAndHostValidation:
    def test_health_endpoint_with_valid_host(self) -> None:
        client = _build_test_client()
        response = client.get("/api/v1/health", headers={"Host": "127.0.0.1:8000"})
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "service": "tymora", "version": "0.1.0"}

    def test_invalid_host_rejected_with_403(self) -> None:
        client = _build_test_client()
        get_resp = client.get("/api/v1/health", headers={"Host": "evil.example:8000"})
        assert get_resp.status_code == 403
        assert get_resp.json()["error"]["code"] == "INVALID_HOST"

        post_resp = client.post(
            "/api/v1/_security-probe",
            headers={
                "Host": "evil.example:8000",
                "Origin": "http://127.0.0.1:5173",
                REQUIRED_CUSTOM_HEADER: "1",
            },
        )
        assert post_resp.status_code == 403
        assert post_resp.json()["error"]["code"] == "INVALID_HOST"


class TestBrowserCSRFAndCORS:
    def test_valid_browser_mutation_accepted(self) -> None:
        client = _build_test_client()
        response = client.post(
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

    def test_missing_custom_header_rejected_with_403(self) -> None:
        client = _build_test_client()
        response = client.post(
            "/api/v1/_security-probe",
            headers={
                "Host": "127.0.0.1:8000",
                "Origin": "http://127.0.0.1:5173",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "CSRF_FAILED"

    def test_invalid_sec_fetch_site_rejected_with_403(self) -> None:
        client = _build_test_client()
        response = client.post(
            "/api/v1/_security-probe",
            headers={
                "Host": "127.0.0.1:8000",
                "Origin": "http://127.0.0.1:5173",
                "Sec-Fetch-Site": "cross-site",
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

    def test_rejected_cors_origin_does_not_receive_allow_origin(self) -> None:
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
        allowed = client.post(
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
