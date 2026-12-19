"""System health endpoints for API v1."""

from fastapi import APIRouter

router = APIRouter(tags=["system"])


@router.get("/health")
def health_check() -> dict[str, str]:
    """Minimal liveness probe."""
    return {"status": "ok", "service": "tymora", "version": "0.1.0"}
