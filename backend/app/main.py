"""Tymora API entrypoint skeleton.

Initialization-stage placeholder. Domain routers and v0.1 features
(sessions, reward engine, wallet, policy) will be wired after architecture review.
"""

from fastapi import FastAPI

app = FastAPI(
    title="Tymora API",
    version="0.1.0",
    description="Personal time-intelligence and productivity reward system.",
    docs_url="/api/v1/docs",
    redoc_url="/api/v1/redoc",
    openapi_url="/api/v1/openapi.json",
)


@app.get("/api/v1/health", tags=["system"])
def health_check() -> dict[str, str]:
    """Minimal liveness probe for local deployment checks."""
    return {"status": "ok"}
