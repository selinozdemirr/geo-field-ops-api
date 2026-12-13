from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from app.api.v1 import api_router
from app.core.config import settings
from app.core.security import init_firebase
from app.db.session import engine

DASHBOARD = Path(__file__).parent / "web" / "index.html"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    init_firebase()
    yield
    await engine.dispose()


app = FastAPI(
    title="geo-field-ops-api",
    version="0.1.0",
    description="Geospatial field incident, maintenance and work order service.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health", tags=["health"])
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
async def dashboard() -> FileResponse:
    # Development console: it signs requests with the X-Dev-User-Uid header, which production ignores.
    if settings.is_production:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return FileResponse(DASHBOARD)


app.include_router(api_router, prefix="/api/v1")
