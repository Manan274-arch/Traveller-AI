from hashlib import sha256
from secrets import token_urlsafe
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response

from src.core.config import settings


def anonymous_owner(request: Request, response: Response) -> str:
    if request.method in {"POST", "PATCH", "DELETE", "PUT"}:
        origin = request.headers.get("origin")
        if (
            (origin is not None and origin not in settings.cors_origins
             and origin != str(request.base_url).rstrip("/"))
            or request.headers.get("x-traveller-csrf") != "1"
        ):
            raise HTTPException(403, "Request origin or CSRF header is invalid.")
    name = "__Host-traveller_session" if settings.session_cookie_secure else "traveller_session"
    token = request.cookies.get(name)
    if not token or len(token) != 43 or not token.isascii():
        token = token_urlsafe(32)
        response.set_cookie(
            name, token, httponly=True, secure=settings.session_cookie_secure,
            samesite="lax", path="/", max_age=60 * 60 * 24 * 30,
        )
    return sha256(token.encode("ascii")).hexdigest()


AnonymousOwner = Annotated[str, Depends(anonymous_owner)]
