"""Work order history (work_order_events), SLA breach flag, database health and Firebase sign-in."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from firebase_admin import auth as firebase_auth
from sqlalchemy import select, text, update

from app.core import security
from app.models import WorkOrder, WorkOrderEvent
from tests.integration.conftest import (
    SQUARE_A,
    _migrate,
    as_user,
    create_work_order,
    create_zone,
    patch_work_order,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
async def order(api) -> dict:
    await create_zone(api, "op-1", "SITE-A", SQUARE_A)
    return await create_work_order(api, "op-1", "SITE-A", 29.0, 41.0)


async def events(api, work_order_id: str, uid: str = "admin-1") -> list[tuple]:
    response = await api.get(f"/api/v1/work-orders/{work_order_id}/events", headers=as_user(uid))
    assert response.status_code == 200, response.text
    return [
        (e["event_type"], e["actor_uid"], e["from_status"], e["to_status"], e["assigned_tech_uid"])
        for e in response.json()
    ]


async def test_full_lifecycle_is_recorded_with_actor_and_time(api, order):
    wo = order["id"]
    assert (await patch_work_order(api, "admin-1", wo, assigned_tech_uid="tech-1")).status_code == 200
    assert (await patch_work_order(api, "tech-1", wo, status="IN_PROGRESS")).status_code == 200
    assert (await patch_work_order(api, "tech-1", wo, status="RESOLVED")).status_code == 200
    assert (await patch_work_order(api, "op-1", wo, status="VERIFIED")).status_code == 200

    assert await events(api, wo) == [
        ("CREATED", "op-1", None, "OPEN", None),
        ("ASSIGNED", "admin-1", None, None, "tech-1"),
        ("STATUS_CHANGED", "admin-1", "OPEN", "ASSIGNED", None),
        ("STATUS_CHANGED", "tech-1", "ASSIGNED", "IN_PROGRESS", None),
        ("STATUS_CHANGED", "tech-1", "IN_PROGRESS", "RESOLVED", None),
        ("STATUS_CHANGED", "op-1", "RESOLVED", "VERIFIED", None),
    ]
    history = (await api.get(f"/api/v1/work-orders/{wo}/events", headers=as_user("op-1"))).json()
    times = [e["created_at"] for e in history]
    assert times == sorted(times)


async def test_rejected_and_no_op_changes_leave_no_event(api, order):
    wo = order["id"]
    assert (await patch_work_order(api, "op-1", wo, assigned_tech_uid="tech-1")).status_code == 403
    assert (await patch_work_order(api, "admin-1", wo, status="VERIFIED")).status_code == 409
    assert (await patch_work_order(api, "admin-1", wo, assigned_tech_uid="op-2")).status_code == 422
    assert len(await events(api, wo)) == 1

    await patch_work_order(api, "admin-1", wo, assigned_tech_uid="tech-1")
    await patch_work_order(api, "admin-1", wo, assigned_tech_uid="tech-1")  # same technician again
    assert [e[0] for e in await events(api, wo)] == ["CREATED", "ASSIGNED", "STATUS_CHANGED"]

    await patch_work_order(api, "admin-1", wo, assigned_tech_uid="tech-2")  # reassignment
    assert (await events(api, wo))[-1] == ("ASSIGNED", "admin-1", None, None, "tech-2")


async def test_history_follows_work_order_visibility(api, order):
    wo = order["id"]
    await patch_work_order(api, "admin-1", wo, assigned_tech_uid="tech-1")
    url = f"/api/v1/work-orders/{wo}/events"
    assert (await api.get(url, headers=as_user("op-1"))).status_code == 200
    assert (await api.get(url, headers=as_user("tech-1"))).status_code == 200
    assert (await api.get(url, headers=as_user("op-2"))).status_code == 403
    assert (await api.get(url, headers=as_user("tech-2"))).status_code == 403
    missing = "/api/v1/work-orders/00000000-0000-0000-0000-000000000000/events"
    assert (await api.get(missing, headers=as_user("admin-1"))).status_code == 404


async def test_repeated_ingest_records_creation_once(api):
    await create_zone(api, "op-1", "SITE-A", SQUARE_A)
    body = {"external_site_id": "SITE-A", "hardware_node_id": "N-9", "latitude": 41.0, "longitude": 29.0,
            "event_type": "VALVE_STUCK"}
    first = await api.post("/api/v1/incidents/ingest", json=body, headers=as_user("op-1"))
    again = await api.post("/api/v1/incidents/ingest", json=body, headers=as_user("op-1"))
    assert (first.status_code, again.status_code) == (201, 200)
    assert await events(api, first.json()["work_order"]["id"]) == [("CREATED", "op-1", None, "OPEN", None)]


async def test_sla_breach_is_computed_by_the_database_and_filterable(api, db_sessions, order):
    on_time = await create_work_order(api, "op-1", "SITE-A", 29.001, 41.001, incident_type="SENSOR_DRIFT")
    assert order["is_sla_breached"] is False

    async with db_sessions() as session:
        await session.execute(
            update(WorkOrder)
            .where(WorkOrder.id == order["id"])
            .values(sla_deadline=datetime.now(UTC) - timedelta(hours=1))
        )
        await session.commit()

    late = (await api.get(f"/api/v1/work-orders/{order['id']}", headers=as_user("op-1"))).json()
    assert late["is_sla_breached"] is True

    def ids(response):
        return [wo["id"] for wo in response.json()]

    breached = await api.get("/api/v1/work-orders", params={"sla_breached": "true"}, headers=as_user("op-1"))
    assert ids(breached) == [order["id"]]
    not_breached = await api.get("/api/v1/work-orders", params={"sla_breached": "false"}, headers=as_user("op-1"))
    assert ids(not_breached) == [on_time["id"]]

    # Only open work orders can be in breach: resolving it clears the flag, even past the deadline.
    await patch_work_order(api, "admin-1", order["id"], assigned_tech_uid="tech-1")
    await patch_work_order(api, "tech-1", order["id"], status="IN_PROGRESS")
    resolved = await patch_work_order(api, "tech-1", order["id"], status="RESOLVED")
    assert resolved.json()["is_sla_breached"] is False


async def test_migration_backfills_creation_events(api, db_sessions):
    """Upgrading to 0003 gives every existing work order a CREATED event."""
    from anyio import to_thread

    await to_thread.run_sync(_migrate, "downgrade", "0002")
    async with db_sessions() as session:
        await session.execute(text(
            "INSERT INTO work_orders (id, external_site_id, reported_by_uid, incident_type, severity, status, "
            "location, priority_score, sla_deadline, created_at) VALUES ("
            "'11111111-1111-1111-1111-111111111111', 'SITE-A', 'op-1', 'PIPE_BURST', 'HIGH', 'ASSIGNED', "
            "ST_GeogFromText('SRID=4326;POINT(29 41)'), 80, now(), '2026-12-01T08:00:00Z')"
        ))
        await session.commit()
    await to_thread.run_sync(_migrate, "upgrade", "head")

    async with db_sessions() as session:
        [event] = await session.scalars(select(WorkOrderEvent))
    assert (event.event_type, event.actor_uid, event.to_status) == ("CREATED", "op-1", "OPEN")
    assert event.created_at == datetime(2026, 12, 1, 8, tzinfo=UTC)


async def test_health_checks_the_real_database(api):
    response = await api.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


async def test_firebase_identity_drives_the_role(api, monkeypatch):
    monkeypatch.setattr(security, "_firebase_app", object())
    tokens = {"admin-token": {"uid": "admin-1"}, "tech-token": {"uid": "tech-1"}}
    monkeypatch.setattr(firebase_auth, "verify_id_token", Mock(side_effect=lambda token, app: tokens[token]))

    me = await api.get("/api/v1/users/me", headers={"Authorization": "Bearer admin-token"})
    assert me.status_code == 200
    assert me.json()["role"] == "admin"
    assert (await api.get("/api/v1/zones", headers={"Authorization": "Bearer tech-token"})).status_code == 403
    # With Firebase configured, the dev header no longer authenticates anyone.
    assert (await api.get("/api/v1/users/me", headers=as_user("admin-1"))).status_code == 401
