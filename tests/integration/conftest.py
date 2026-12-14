"""Fixtures for tests against a real PostGIS database.

Integration tests run only when TEST_DATABASE_URL points to a disposable PostGIS database, e.g.
TEST_DATABASE_URL=postgresql+asyncpg://geo:geo@localhost:5432/geo_field_ops_test
Each test rebuilds the schema with the Alembic migrations (downgrade to base, upgrade to head).
"""

import os
from pathlib import Path

import anyio
import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.v1.incidents import ingest_limiter
from app.db.session import get_session
from app.main import app
from app.models import RoleType, UserRole

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
ROOT = Path(__file__).resolve().parents[2]

USERS = {
    "admin-1": RoleType.ADMIN,
    "op-1": RoleType.OPERATOR,
    "op-2": RoleType.OPERATOR,
    "tech-1": RoleType.TECHNICIAN,
    "tech-2": RoleType.TECHNICIAN,
}

# Two sites far apart: SITE-A around (29.0, 41.0), SITE-B around (32.85, 39.93).
SQUARE_A = [[28.99, 40.99], [29.01, 40.99], [29.01, 41.01], [28.99, 41.01], [28.99, 40.99]]
SQUARE_B = [[32.84, 39.92], [32.86, 39.92], [32.86, 39.94], [32.84, 39.94], [32.84, 39.92]]


def as_user(uid: str) -> dict[str, str]:
    return {"X-Dev-User-Uid": uid}


def _migrate(direction: str, revision: str) -> None:
    config = Config()
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", TEST_DATABASE_URL.replace("%", "%%"))
    getattr(command, direction)(config, revision)


@pytest.fixture
async def api():
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL (PostGIS) is not set")

    await anyio.to_thread.run_sync(_migrate, "downgrade", "base")
    await anyio.to_thread.run_sync(_migrate, "upgrade", "head")

    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        session.add_all(
            UserRole(firebase_uid=uid, email=f"{uid}@example.com", role=role) for uid, role in USERS.items()
        )
        await session.commit()

    async def override_session():
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    ingest_limiter.reset()  # in-memory: requests of earlier tests must not count against this one
    app.state.test_sessions = sessions
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client
    finally:
        app.dependency_overrides.clear()
        del app.state.test_sessions
        await engine.dispose()


@pytest.fixture
def db_sessions(api):
    """Session factory bound to the same test database as `api`."""
    return app.state.test_sessions


async def create_zone(api: AsyncClient, uid: str, site: str, square: list, **extra) -> dict:
    response = await api.post(
        "/api/v1/zones",
        json={
            "external_site_id": site,
            "name": f"{site} block",
            "geometry": {"type": "Polygon", "coordinates": [square]},
            **extra,
        },
        headers=as_user(uid),
    )
    assert response.status_code == 201, response.text
    return response.json()


async def create_work_order(
    api: AsyncClient,
    uid: str,
    site: str,
    lon: float,
    lat: float,
    incident_type: str = "VALVE_STUCK",
    severity: str = "HIGH",
    **extra,
) -> dict:
    response = await api.post(
        "/api/v1/work-orders",
        json={
            "external_site_id": site,
            "incident_type": incident_type,
            "severity": severity,
            "location": {"type": "Point", "coordinates": [lon, lat]},
            **extra,
        },
        headers=as_user(uid),
    )
    assert response.status_code == 201, response.text
    return response.json()


async def patch_work_order(api: AsyncClient, uid: str, work_order_id: str, **body):
    return await api.patch(f"/api/v1/work-orders/{work_order_id}", json=body, headers=as_user(uid))
