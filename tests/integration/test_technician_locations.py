"""Technician locations and nearest-technician recommendations (ST_Distance on geography, metres)."""

import math

import pytest

from scripts.seed_demo import seed
from tests.integration.conftest import SQUARE_A, as_user, create_work_order, create_zone

pytestmark = pytest.mark.anyio


def haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """Great-circle distance on a sphere: within ~0.5% of PostGIS's spheroid distance."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6_371_008.8 * math.asin(math.sqrt(a))


async def put_location(api, uid: str, lon: float, lat: float):
    return await api.put(
        "/api/v1/users/me/location", json={"latitude": lat, "longitude": lon}, headers=as_user(uid)
    )


async def recommend(api, work_order_id: str, uid: str = "admin-1", **params):
    return await api.get(
        f"/api/v1/work-orders/{work_order_id}/recommended-technicians", params=params, headers=as_user(uid)
    )


@pytest.fixture
async def order(api) -> dict:
    await create_zone(api, "op-1", "SITE-A", SQUARE_A)
    return await create_work_order(api, "op-1", "SITE-A", 29.0, 41.0)


async def test_technicians_and_admins_report_their_location(api):
    response = await put_location(api, "tech-1", 29.0, 41.003)
    assert response.status_code == 200
    body = response.json()
    assert body["location"] == {"type": "Point", "coordinates": [29.0, 41.003]}
    assert body["location_updated_at"] is not None
    assert (await api.get("/api/v1/users/me", headers=as_user("tech-1"))).json()["location"] == body["location"]

    assert (await put_location(api, "admin-1", 29.0, 41.0)).status_code == 200
    assert (await put_location(api, "op-1", 29.0, 41.0)).status_code == 403
    assert (await put_location(api, "tech-1", 29.0, 91.0)).status_code == 422


async def test_nearest_technicians_are_ranked_by_distance_in_metres(api, order):
    await put_location(api, "tech-2", 29.02, 41.0)    # ~1.7 km east
    await put_location(api, "tech-1", 29.0, 41.003)   # ~330 m north
    await put_location(api, "admin-1", 29.0, 41.0)    # not a technician: never recommended
    # A technician who never reported a location is left out.
    await api.put("/api/v1/users/tech-3", json={"role": "technician"}, headers=as_user("admin-1"))

    response = await recommend(api, order["id"])
    assert response.status_code == 200
    ranked = response.json()
    assert [t["firebase_uid"] for t in ranked] == ["tech-1", "tech-2"]
    assert ranked[0]["email"] == "tech-1@example.com"
    for tech, (lon, lat) in zip(ranked, [(29.0, 41.003), (29.02, 41.0)], strict=True):
        assert tech["distance_m"] == pytest.approx(haversine_m(29.0, 41.0, lon, lat), rel=0.01)
    assert 300 < ranked[0]["distance_m"] < 360

    # Moving changes the ranking at once.
    await put_location(api, "tech-2", 29.0, 41.0005)
    assert [t["firebase_uid"] for t in (await recommend(api, order["id"])).json()] == ["tech-2", "tech-1"]
    assert len((await recommend(api, order["id"], limit=1)).json()) == 1


async def test_recommendations_are_for_admins_only(api, order):
    assert (await recommend(api, order["id"], uid="op-1")).status_code == 403
    assert (await recommend(api, order["id"], uid="tech-1")).status_code == 403
    missing = "00000000-0000-0000-0000-000000000000"
    assert (await recommend(api, missing)).status_code == 404


async def test_demo_seed_places_each_technician_nearest_to_their_area(api, db_sessions):
    async with db_sessions() as session:
        await seed(session)
    orders = (await api.get("/api/v1/work-orders", headers=as_user("admin-1"))).json()
    nearest = {
        o["hardware_node_id"]: (await recommend(api, o["id"])).json()[0]["firebase_uid"]
        for o in orders
        if o["hardware_node_id"]
    }
    assert nearest["GZT-N-101"] == "tech-1"  # northern parcel
    assert nearest["GZT-N-204"] == "tech-2"  # pump station
