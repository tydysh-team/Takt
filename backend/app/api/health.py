from socket import gaierror
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security_events import security_event
from app.db.session import get_db_session
from app.schemas.health import HealthResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    """Report process health without depending on domain state."""
    return HealthResponse(status="ok")


@router.get("/ready", response_model=HealthResponse)
async def ready(session: Annotated[AsyncSession, Depends(get_db_session)]) -> HealthResponse:
    """Check that the application can read its migrated database."""
    try:
        version = await session.scalar(text("SELECT version_num FROM alembic_version LIMIT 1"))
    except (OperationalError, ConnectionError, TimeoutError, gaierror):
        security_event("database_failed", "postgresql", "failure", "readiness_connection")
        raise HTTPException(status_code=503, detail="Database unavailable") from None
    if version is None:
        raise HTTPException(status_code=503, detail="Database migration required")
    return HealthResponse(status="ok")

