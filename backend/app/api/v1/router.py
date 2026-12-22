"""API v1 router registration."""

from fastapi import APIRouter

from app.api.v1.debt import router as debt_router
from app.api.v1.extensions import router as extensions_router
from app.api.v1.health import router as health_router
from app.api.v1.policy import router as policy_router
from app.api.v1.sessions import router as sessions_router
from app.api.v1.wallet import router as wallet_router

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(health_router)
api_v1_router.include_router(policy_router)
api_v1_router.include_router(sessions_router)
api_v1_router.include_router(wallet_router)
api_v1_router.include_router(extensions_router)
api_v1_router.include_router(debt_router)
