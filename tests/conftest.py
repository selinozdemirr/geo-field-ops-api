import os

# Configure before the app is imported: test env, no Firebase credentials -> dev auth.
os.environ["ENV"] = "test"
os.environ.pop("FIREBASE_CREDENTIALS_PATH", None)

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def client() -> AsyncClient:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.fixture
def auth_headers() -> dict[str, str]:
    return {"X-Dev-User-Uid": "operator-1"}
