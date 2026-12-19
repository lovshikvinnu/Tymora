"""Localhost security middleware: Host, Origin, Sec-Fetch-Site, CSRF header, and CORS."""

from typing import Literal
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from app.core.config import Settings
from app.core.exceptions import error_envelope

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_ALLOWED_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_SUPPORTED_METHODS = _SAFE_METHODS | _ALLOWED_MUTATING_METHODS
_ALLOWED_SEC_FETCH_SITES = frozenset({"same-origin", "same-site"})
REQUIRED_CUSTOM_HEADER = "X-Tymora-Request"


def classify_request_origin(request: Request) -> Literal["browser", "non_browser"]:
    """Distinguish browser-originated requests from non-browser local service requests."""
    if any(
        header in request.headers
        for header in ("origin", "referer", "sec-fetch-site")
    ):
        return "browser"
    return "non_browser"


def _extract_origin_from_headers(request: Request) -> str | None:
    origin = request.headers.get("origin")
    if origin:
        parsed = urlparse(origin.strip())
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}".lower()
        return origin.strip().lower()

    referer = request.headers.get("referer")
    if referer:
        parsed = urlparse(referer.strip())
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}".lower()
        return referer.strip().lower()

    return None


def _forbidden(code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=403, content=error_envelope(code=code, message=message))


def _method_not_allowed(method: str) -> JSONResponse:
    return JSONResponse(
        status_code=405,
        content=error_envelope(
            code="METHOD_NOT_ALLOWED",
            message=f"HTTP method {method!r} is not supported.",
        ),
        headers={"Allow": ", ".join(sorted(_SUPPORTED_METHODS))},
    )


class LocalhostSecurityMiddleware(BaseHTTPMiddleware):
    """Enforce Host validation and deny-by-default CSRF defenses on localhost."""

    def __init__(self, app: FastAPI, settings: Settings) -> None:
        super().__init__(app)
        self._allowed_hosts = set(settings.allowed_hosts)
        self._allowed_origins = set(settings.cors_origins)
        self._allow_trusted_local_services = settings.allow_trusted_local_services

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        host_header = request.headers.get("host", "").strip().lower()
        if not host_header or host_header not in self._allowed_hosts:
            return _forbidden(
                "INVALID_HOST",
                f"Host header {host_header!r} is not allowed.",
            )

        method = request.method.upper()
        if method in _SAFE_METHODS:
            return await call_next(request)

        # Deny-by-default: apply origin, CSRF, or local-service protections to ALL non-safe methods.
        source_type = classify_request_origin(request)
        if source_type == "browser":
            origin = _extract_origin_from_headers(request)
            if not origin or origin not in self._allowed_origins:
                return _forbidden(
                    "ORIGIN_NOT_ALLOWED",
                    f"Origin {origin!r} is not in the allowed local origins.",
                )

            sec_fetch_site = request.headers.get("sec-fetch-site")
            if sec_fetch_site is not None:
                normalized_site = sec_fetch_site.strip().lower()
                if normalized_site not in _ALLOWED_SEC_FETCH_SITES:
                    return _forbidden(
                        "CSRF_FAILED",
                        f"Sec-Fetch-Site {normalized_site!r} rejected.",
                    )

            custom_header = request.headers.get(REQUIRED_CUSTOM_HEADER, "").strip()
            if not custom_header:
                return _forbidden(
                    "CSRF_FAILED",
                    f"Missing required {REQUIRED_CUSTOM_HEADER} header.",
                )
        else:
            if not self._allow_trusted_local_services:
                return _forbidden(
                    "LOCAL_SERVICE_NOT_ENABLED",
                    "Non-browser state-changing service requests are disabled in v0.1.",
                )
            custom_header = request.headers.get(REQUIRED_CUSTOM_HEADER, "").strip()
            if not custom_header:
                return _forbidden(
                    "CSRF_FAILED",
                    f"Missing required {REQUIRED_CUSTOM_HEADER} header.",
                )

        if method not in _ALLOWED_MUTATING_METHODS:
            return _method_not_allowed(method)

        return await call_next(request)


def configure_security(app: FastAPI, settings: Settings) -> None:
    """Register CORS (inner) and LocalhostSecurityMiddleware (outer)."""
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", REQUIRED_CUSTOM_HEADER, "Idempotency-Key"],
    )
    app.add_middleware(LocalhostSecurityMiddleware, settings=settings)
