"""GET /api/v1/stats: SLA and operations counters, scoped like GET /work-orders."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update

from app.models import WorkOrder
from tests.integration.conftest import SQUARE_A, SQUARE_B, as_user, create_work_order, create_zone, patch_work_order

pytestmark = pytest.mark.anyio


async def stats(api, uid: str) -> dict:
    response = await api.get("/api/v1/stats", headers=as_user(uid))
    assert response.status_code == 200, response.text
    return response.json()


async def set_times(db_sessions, work_order_id: str, **values) -> None:
    async with db_sessions() as session:
        await session.execute(update(WorkOrder).where(WorkOrder.id == work_order_id).values(**values))
        await session.commit()


async def resolve(api, work_order_id: str, *, verify: bool = False) -> None:
    for uid, body in [
        ("admin-1", {"assigned_tech_uid": "tech-1"}),
        ("tech-1", {"status": "IN_PROGRESS"}),
        ("tech-1", {"status": "RESOLVED"}),
        *([("op-1", {"status": "VERIFIED"})] if verify else []),
    ]:
        response = await patch_work_order(api, uid, work_order_id, **body)
        assert response.status_code == 200, response.text


async def test_counts_and_compliance_follow_the_callers_sites(api, db_sessions):
    await create_zone(api, "op-1", "SITE-A", SQUARE_A)
    await create_zone(api, "op-2", "SITE-B", SQUARE_B)
    now = datetime.now(UTC)

    def on_a(lon_offset: float, **kwargs):
        return create_work_order(api, "op-1", "SITE-A", 29.0 + lon_offset, 41.0, **kwargs)

    # SITE-A: open orders
    await on_a(0.000, incident_type="PIPE_BURST", severity="CRITICAL")  # at risk: CRITICAL
    await on_a(0.001, incident_type="SENSOR_DRIFT", severity="LOW")  # 7 days left: fine
    breached = await on_a(0.002, incident_type="VALVE_STUCK", severity="HIGH", hardware_node_id="N-2")
    await set_times(db_sessions, breached["id"], sla_deadline=now - timedelta(hours=1))  # at risk and breached
    due_soon = await on_a(0.003, incident_type="SENSOR_DRIFT", severity="MEDIUM", hardware_node_id="N-3")
    await set_times(db_sessions, due_soon["id"], sla_deadline=now + timedelta(hours=2))  # at risk: < 4 h left
    # SITE-A: resolved orders, one on time (verified) and one late
    on_time = await on_a(0.004, incident_type="LOW_BATTERY", severity="LOW", hardware_node_id="N-4")
    await resolve(api, on_time["id"], verify=True)
    late = await on_a(0.005, incident_type="LOW_BATTERY", severity="LOW", hardware_node_id="N-5")
    await resolve(api, late["id"])
    await set_times(db_sessions, late["id"], sla_deadline=now - timedelta(days=1))
    # SITE-B: one open order of another operator
    await create_work_order(api, "op-2", "SITE-B", 32.85, 39.93)

    assert await stats(api, "op-1") == {
        "open": 4,
        "sla_at_risk": 3,
        "sla_breached": 1,
        "resolved": 2,
        "resolved_on_time": 1,
        "sla_compliance_pct": 33.3,  # 1 on time / (2 resolved + 1 open breach)
    }
    assert (await stats(api, "op-2"))["open"] == 1
    admin = await stats(api, "admin-1")
    assert (admin["open"], admin["resolved"]) == (5, 2)
    # Technicians count the work orders assigned to them: the two they resolved.
    assert await stats(api, "tech-1") == {
        "open": 0,
        "sla_at_risk": 0,
        "sla_breached": 0,
        "resolved": 2,
        "resolved_on_time": 1,
        "sla_compliance_pct": 50.0,
    }

    # The counters agree with what each user can list.
    for uid in ("admin-1", "op-1", "op-2", "tech-1"):
        listed = (await api.get("/api/v1/work-orders", params={"limit": 500}, headers=as_user(uid))).json()
        counted = await stats(api, uid)
        assert counted["open"] == sum(o["status"] in {"OPEN", "ASSIGNED", "IN_PROGRESS"} for o in listed)
        assert counted["sla_breached"] == sum(o["is_sla_breached"] for o in listed)


async def test_compliance_is_null_until_something_can_be_measured(api):
    assert await stats(api, "op-1") == {
        "open": 0,
        "sla_at_risk": 0,
        "sla_breached": 0,
        "resolved": 0,
        "resolved_on_time": 0,
        "sla_compliance_pct": None,
    }
    await create_zone(api, "op-1", "SITE-A", SQUARE_A)
    await create_work_order(api, "op-1", "SITE-A", 29.0, 41.0, severity="LOW")
    assert (await stats(api, "op-1"))["sla_compliance_pct"] is None  # open and within SLA: nothing to measure


async def test_stats_require_a_role(api):
    assert (await api.get("/api/v1/stats")).status_code == 401
    assert (await api.get("/api/v1/stats", headers=as_user("nobody"))).status_code == 403
