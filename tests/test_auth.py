import pytest

from app.core.config import settings

pytestmark = pytest.mark.anyio

# Requests that pass authentication need a role from the database: see tests/integration/test_rbac.py.


async def test_missing_credentials_is_rejected(client):
    response = await client.get("/api/v1/work-orders")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


async def test_dev_header_is_ignored_in_production(client, auth_headers, monkeypatch):
    monkeypatch.setattr(settings, "ENV", "production")
    response = await client.get("/api/v1/work-orders", headers=auth_headers)
    assert response.status_code == 401
