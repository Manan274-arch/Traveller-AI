from fastapi import APIRouter

from api.routes.conversation import router as conversation_router
from api.routes.health import router as health_router
from api.routes.itineraries import router as itinerary_router
from api.routes.refinement import router as refinement_router
from api.routes.runs import router as run_router
from api.routes.trips import router as trip_router
from src.core.config import settings

api_router = APIRouter(prefix=settings.api_prefix)
api_router.include_router(health_router)
api_router.include_router(trip_router)
api_router.include_router(conversation_router)
api_router.include_router(refinement_router)
api_router.include_router(itinerary_router)
api_router.include_router(run_router)
