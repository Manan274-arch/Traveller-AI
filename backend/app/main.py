import logging

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware

from fastapi.responses import JSONResponse

from backend.app.api.router import api_router
from backend.app.core.config import settings
from backend.app.core.exceptions import TripNotFoundError

logging.basicConfig(level=logging.DEBUG if settings.debug else logging.INFO)

app = FastAPI(title=settings.app_name, version=settings.app_version, debug=settings.debug)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Content-Type"],
)
app.include_router(api_router)


@app.exception_handler(TripNotFoundError)
async def handle_trip_not_found(
    request: Request, exc: TripNotFoundError
) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"detail": str(exc)},
    )


@app.get("/", summary="Get application information")
def root() -> dict[str, str]:
    return {"name": settings.app_name, "version": settings.app_version}
