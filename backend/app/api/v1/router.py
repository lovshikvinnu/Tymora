"""API v1 router registration."""

from fastapi import APIRouter

from app.api.v1.agent_commands import router as agent_commands_router
from app.api.v1.agent_enforcement_preferences import router as agent_enforcement_preferences_router
from app.api.v1.agent_enrollment import router as agent_enrollment_router
from app.api.v1.agent_heartbeat import router as agent_heartbeat_router
from app.api.v1.agent_leases import router as agent_leases_router
from app.api.v1.debt import router as debt_router
from app.api.v1.devices import router as devices_router
from app.api.v1.enforcement_preferences import router as enforcement_preferences_router
from app.api.v1.entertainment import router as entertainment_router
from app.api.v1.extensions import router as extensions_router
from app.api.v1.health import router as health_router
from app.api.v1.policy import router as policy_router
from app.api.v1.sessions import router as sessions_router
from app.api.v1.target_exclusions import router as target_exclusions_router
from app.api.v1.targets import router as targets_router
from app.api.v1.wallet import router as wallet_router

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(health_router)
api_v1_router.include_router(policy_router)
api_v1_router.include_router(sessions_router)
api_v1_router.include_router(wallet_router)
api_v1_router.include_router(extensions_router)
api_v1_router.include_router(debt_router)
api_v1_router.include_router(devices_router)
api_v1_router.include_router(enforcement_preferences_router)
api_v1_router.include_router(targets_router)
api_v1_router.include_router(target_exclusions_router)
api_v1_router.include_router(entertainment_router)
api_v1_router.include_router(agent_enrollment_router)
api_v1_router.include_router(agent_enforcement_preferences_router)
api_v1_router.include_router(agent_heartbeat_router)
api_v1_router.include_router(agent_leases_router)
api_v1_router.include_router(agent_commands_router)
