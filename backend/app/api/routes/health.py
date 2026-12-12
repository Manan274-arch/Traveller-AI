from typing import Literal

from fastapi import APIRouter

router = APIRouter(tags=["Health"])


@router.get("/health", summary="Check service health")
def health() -> dict[str, Literal["ok"]]:
    """Report that the API can serve requests."""
    return {"status": "ok"}
