from fastapi import APIRouter

from backend.app.api.routes.health import router as health_router
from backend.app.api.routes.trips import router as trip_router
from backend.app.core.config import settings

api_router = APIRouter(prefix=settings.api_prefix)
api_router.include_router(health_router)
api_router.include_router(trip_router)
