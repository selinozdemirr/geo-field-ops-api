import asyncio

import pytest

from app import main
from app.db.session import get_session

pytestmark = pytest.mark.anyio


class FakeSession:
    def __init__(self, error: Exception | None = None, delay: float = 0):
        self.error, self.delay, self.statements = error, delay, []

    async def execute(self, statement):
        self.statements.append(str(statement))
        await asyncio.sleep(self.delay)
        if self.error:
            raise self.error


@pytest.fixture
def db(monkeypatch):
    """Replace the database session of /health with a FakeSession the test configures."""

    def use(session: FakeSession) -> FakeSession:
        async def override():
            yield session

        main.app.dependency_overrides[get_session] = override
        return session

    yield use
    main.app.dependency_overrides.pop(get_session, None)


async def test_health_runs_select_1(client, db):
    session = db(FakeSession())
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}
    assert session.statements == ["SELECT 1"]


async def test_health_is_503_when_the_database_fails(client, db):
    db(FakeSession(error=ConnectionRefusedError("connection refused")))
    response = await client.get("/health")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable", "database": "unreachable"}


async def test_health_is_503_when_the_database_hangs(client, db, monkeypatch):
    monkeypatch.setattr(main, "HEALTH_DB_TIMEOUT_S", 0.05)
    db(FakeSession(delay=5))
    response = await client.get("/health")
    assert response.status_code == 503
