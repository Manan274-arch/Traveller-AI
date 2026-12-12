import logging

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware

from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError, IntegrityError, OperationalError, SQLAlchemyError, TimeoutError

from backend.app.api.router import api_router
from backend.app.core.config import settings
from backend.app.core.exceptions import DatabaseUnavailableError, TripNotFoundError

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


@app.exception_handler(DatabaseUnavailableError)
@app.exception_handler(SQLAlchemyError)
async def handle_database_error(request: Request, exc: Exception) -> JSONResponse:
    if isinstance(exc, (DatabaseUnavailableError, OperationalError, TimeoutError)):
        return JSONResponse(status_code=503, content={"detail": "Database unavailable."})
    if isinstance(exc, (DataError, IntegrityError)):
        return JSONResponse(status_code=422, content={"detail": "Trip data cannot be stored."})
    return JSONResponse(status_code=500, content={"detail": "Database operation failed."})


@app.get("/", summary="Get application information")
def root() -> dict[str, str]:
    return {"name": settings.app_name, "version": settings.app_version}
