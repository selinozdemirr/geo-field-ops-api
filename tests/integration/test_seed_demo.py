import pytest

from scripts.seed_demo import SITE, WORK_ORDERS, seed
from tests.integration.conftest import as_user

pytestmark = pytest.mark.anyio


async def test_seed_demo_loads_once_and_follows_access_rules(api, db_sessions):
    async with db_sessions() as session:
        assert await seed(session) == {"users": 4, "zones": 2, "work_orders": len(WORK_ORDERS), "readings": 2}
    async with db_sessions() as session:
        again = await seed(session)
    assert (again["work_orders"], again["readings"]) == (0, 0)  # re-run adds nothing

    orders = (await api.get("/api/v1/work-orders", headers=as_user("op-1"))).json()
    assert len(orders) == len(WORK_ORDERS)
    assert orders[0]["priority_score"] == 100  # CRITICAL pipe burst first
    assert {o["external_site_id"] for o in orders} == {SITE}
    in_zone = [o for o in orders if o["hardware_node_id"]]
    assert all(o["zone_id"] for o in in_zone)  # every node sits inside a demo zone (ST_Covers)

    tech_orders = (await api.get("/api/v1/work-orders", headers=as_user("tech-1"))).json()
    assert {o["status"] for o in tech_orders} == {"ASSIGNED", "IN_PROGRESS", "RESOLVED"}


async def test_demo_parcel_card_has_thresholds_and_a_reading(api, db_sessions):
    async with db_sessions() as session:
        await seed(session)
    zones = {z["name"]: z for z in (await api.get("/api/v1/zones", headers=as_user("op-1"))).json()}
    parcel = zones["Kuzey Sulama Parseli"]
    assert parcel["metadata_json"]["crop_type"] == "pistachio"
    assert (parcel["metadata_json"]["min_moisture"], parcel["metadata_json"]["max_moisture"]) == (25, 45)

    card = (await api.get(f"/api/v1/zones/{parcel['id']}/status", headers=as_user("op-1"))).json()
    assert card["latest_reading"]["hardware_node_id"] == "GZT-N-101"
    assert 25 <= card["latest_reading"]["moisture"] <= 45  # inside the thresholds: no work order from it
    assert card["open_work_orders"] == 2  # the CRITICAL pipe burst and the sensor drift
