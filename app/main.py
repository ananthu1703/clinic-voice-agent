from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import dashboard, health, voice
from app.config import get_settings
from app.db import create_engine, create_session_factory


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # The engine (connection pool) lives exactly as long as the app.
    engine = create_engine(get_settings().database_url)
    app.state.session_factory = create_session_factory(engine)
    yield
    await engine.dispose()


app = FastAPI(title="Clinic Voice Receptionist", version="0.1.0", lifespan=lifespan)
app.include_router(health.router, prefix="/api/v1")
app.include_router(voice.router, prefix="/api/v1")
app.include_router(dashboard.router, prefix="/api/v1")
