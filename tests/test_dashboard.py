import pytest

from app.core.config import settings

pytestmark = pytest.mark.anyio


async def test_dashboard_is_served_outside_production(client):
    response = await client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "Saha Operasyon Paneli" in response.text
    assert 'integrity="sha256-' in response.text  # CDN assets are pinned


async def test_dashboard_is_disabled_in_production(client, monkeypatch):
    monkeypatch.setattr(settings, "ENV", "production")
    assert (await client.get("/")).status_code == 404


async def test_dashboard_is_not_part_of_the_api_schema(client):
    assert "/" not in (await client.get("/openapi.json")).json()["paths"]
