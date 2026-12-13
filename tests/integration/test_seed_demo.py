import pytest

from scripts.seed_demo import SITE, WORK_ORDERS, seed
from tests.integration.conftest import as_user

pytestmark = pytest.mark.anyio


async def test_seed_demo_loads_once_and_follows_access_rules(api, db_sessions):
    async with db_sessions() as session:
        assert await seed(session) == {"users": 3, "zones": 2, "work_orders": len(WORK_ORDERS)}
    async with db_sessions() as session:
        assert (await seed(session))["work_orders"] == 0  # re-run adds nothing

    orders = (await api.get("/api/v1/work-orders", headers=as_user("op-1"))).json()
    assert len(orders) == len(WORK_ORDERS)
    assert orders[0]["priority_score"] == 100  # CRITICAL pipe burst first
    assert {o["external_site_id"] for o in orders} == {SITE}
    in_zone = [o for o in orders if o["hardware_node_id"]]
    assert all(o["zone_id"] for o in in_zone)  # every node sits inside a demo zone (ST_Covers)

    tech_orders = (await api.get("/api/v1/work-orders", headers=as_user("tech-1"))).json()
    assert {o["status"] for o in tech_orders} == {"ASSIGNED", "IN_PROGRESS", "RESOLVED"}
