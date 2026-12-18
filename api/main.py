import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import DataError, IntegrityError, OperationalError, SQLAlchemyError, TimeoutError

from api.router import api_router
from src.core.config import settings
from src.core.exceptions import (
    DatabaseUnavailableError,
    StoredTripDataError,
    TripNotFoundError,
    TripRequirementsValidationError,
    TripStateConflictError,
)

logging.basicConfig(level=logging.DEBUG if settings.debug else logging.INFO)
# HTTP client request URLs can contain provider credentials.
for logger_name in ("httpx", "httpcore", "httpx2", "httpcore2", "groq", "openai"):
    logging.getLogger(logger_name).setLevel(logging.WARNING)

app = FastAPI(title=settings.app_name, version=settings.app_version, debug=settings.debug)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "X-Traveller-CSRF"],
    allow_credentials=True,
)
app.include_router(api_router)

FRONTEND_DIST = Path(__file__).resolve().parents[1] / "frontend" / "dist"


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


@app.exception_handler(TripStateConflictError)
async def handle_trip_state_conflict(request: Request, exc: TripStateConflictError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc), "code": exc.code})


@app.exception_handler(TripRequirementsValidationError)
async def handle_trip_requirements_error(
    request: Request, exc: TripRequirementsValidationError
) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": exc.details})


@app.exception_handler(RequestValidationError)
async def handle_request_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
    details = [
        {
            "loc": error["loc"],
            "type": error["type"],
            "msg": (
                "Value does not match a supported variant."
                if error["type"] == "union_tag_invalid"
                else error["msg"]
            ),
        }
        for error in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": details})


@app.exception_handler(StoredTripDataError)
async def handle_stored_trip_data_error(request: Request, exc: StoredTripDataError) -> JSONResponse:
    return JSONResponse(status_code=500, content={"detail": "Stored trip requirements cannot be read."})


@app.get("/", summary="Get application information", response_model=dict[str, str])
def root(request: Request) -> dict[str, str] | FileResponse | JSONResponse:
    if settings.serve_frontend:
        if "text/html" in request.headers.get("accept", ""):
            return frontend_index()
        return JSONResponse({"name": settings.app_name, "version": settings.app_version}, headers={"Vary": "Accept"})
    return {"name": settings.app_name, "version": settings.app_version}


def frontend_index() -> FileResponse:
    return FileResponse(FRONTEND_DIST / "index.html", headers={"Cache-Control": "no-cache", "Vary": "Accept"})


if settings.serve_frontend:
    if not settings.session_cookie_secure:
        raise RuntimeError("Production frontend serving requires secure session cookies.")
    if not (FRONTEND_DIST / "index.html").is_file():
        raise RuntimeError("Build the frontend before enabling production frontend serving.")

    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="frontend-assets")
    app.add_api_route("/trips/{trip_id}", frontend_index, methods=["GET", "HEAD"], include_in_schema=False)
    app.add_api_route("/trips/{trip_id}/itinerary", frontend_index, methods=["GET", "HEAD"], include_in_schema=False)

    @app.api_route("/{filename}", methods=["GET", "HEAD"], include_in_schema=False)
    def frontend_public_file(filename: str) -> FileResponse:
        if filename == "index.html":
            return frontend_index()
        public_file = (FRONTEND_DIST / filename).resolve()
        if public_file.parent != FRONTEND_DIST or not public_file.is_file() or filename.startswith("."):
            raise HTTPException(status_code=404, detail="Not Found")
        return FileResponse(public_file)
