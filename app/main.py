import asyncio
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from sqlalchemy import text

from app.api.v1 import api_router
from app.core.config import settings
from app.core.logging import configure_logging, request_id_var
from app.core.security import init_firebase
from app.db.session import SessionDep, engine

DASHBOARD = Path(__file__).parent / "web" / "index.html"
HEALTH_DB_TIMEOUT_S = 3
# An incoming X-Request-ID is kept (to follow a request across services) only if it looks like an id.
REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,64}")

configure_logging()
logger = logging.getLogger(__name__)
request_logger = logging.getLogger("app.request")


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
    expose_headers=["X-Request-ID", "Retry-After"],
)


@app.middleware("http")
async def log_requests(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """One structured log line per request (request_id, method, path, status, duration_ms);
    the request id is echoed in the X-Request-ID response header."""
    incoming = request.headers.get("x-request-id", "")
    request_id = incoming if REQUEST_ID_PATTERN.fullmatch(incoming) else uuid.uuid4().hex
    token = request_id_var.set(request_id)
    started = time.perf_counter()
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR  # if the app raises, the client gets a 500
    try:
        response = await call_next(request)
        status_code = response.status_code
    finally:
        request_logger.log(
            logging.ERROR if status_code >= 500 else logging.INFO,
            "request",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status": status_code,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        request_id_var.reset(token)
    response.headers["X-Request-ID"] = request_id
    return response


@app.get(
    "/health",
    tags=["health"],
    responses={503: {"description": "The database is unreachable", "content": {"application/json": {}}}},
)
async def health(session: SessionDep, response: Response) -> dict[str, str]:
    """Liveness and readiness: the service is healthy only if the database answers `SELECT 1`."""
    try:
        async with asyncio.timeout(HEALTH_DB_TIMEOUT_S):
            await session.execute(text("SELECT 1"))
    except Exception:  # any failure (refused, timed out, auth) means not ready
        logger.exception("Health check: database unreachable")
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "unavailable", "database": "unreachable"}
    return {"status": "ok", "database": "ok"}


@app.get("/", include_in_schema=False)
async def dashboard() -> FileResponse:
    # Development console: it signs requests with the X-Dev-User-Uid header, which production ignores.
    if settings.is_production:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return FileResponse(DASHBOARD)


app.include_router(api_router, prefix="/api/v1")
