from fastapi import APIRouter, Response, status
from sqlalchemy import text

from app.db import SessionDep

router = APIRouter(tags=["health"])


@router.get("/health")
async def health(session: SessionDep, response: Response) -> dict[str, str]:
    """Liveness plus a database round trip, so a broken DB shows up as 503."""
    try:
        await session.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001 (any DB failure means "not healthy")
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "error", "database": "unreachable"}
    return {"status": "ok", "database": "ok"}
