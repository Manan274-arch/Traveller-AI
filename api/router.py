from fastapi import APIRouter

from api.routes.health import router as health_router
from api.routes.itineraries import router as itinerary_router
from api.routes.trips import router as trip_router
from src.core.config import settings

api_router = APIRouter(prefix=settings.api_prefix)
api_router.include_router(health_router)
api_router.include_router(trip_router)
api_router.include_router(itinerary_router)
