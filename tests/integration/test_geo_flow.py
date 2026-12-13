"""Geographic work order flow: zone matching (ST_Covers), nearby search (ST_DWithin), lifecycle."""

import pytest

from tests.integration.conftest import SQUARE_A, as_user, create_work_order, create_zone, patch_work_order

pytestmark = pytest.mark.anyio


async def test_zone_rejects_invalid_polygon(api):
    bowtie = [[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]
    response = await api.post(
        "/api/v1/zones",
        json={"external_site_id": "SITE-A", "name": "Bad", "geometry": {"type": "Polygon", "coordinates": [bowtie]}},
        headers=as_user("op-1"),
    )
    assert response.status_code == 422


async def test_work_order_geo_flow(api):
    zone = await create_zone(api, "op-1", "SITE-A", SQUARE_A)
    assert zone["geometry"]["type"] == "Polygon"
    assert zone["owner_uid"] == "op-1"

    inside = await create_work_order(api, "op-1", "SITE-A", 29.0, 41.0, "PIPE_BURST", "CRITICAL")
    assert inside["zone_id"] == zone["id"]  # resolved with ST_Covers
    assert inside["priority_score"] == 100
    assert inside["status"] == "OPEN"
    assert inside["reported_by_uid"] == "op-1"
    assert inside["location"] == {"type": "Point", "coordinates": [29.0, 41.0]}

    outside = await create_work_order(api, "op-1", "SITE-A", 29.1, 41.1, "ROUTINE_MAINTENANCE", "LOW")
    assert outside["zone_id"] is None

    nearby = await api.get(
        "/api/v1/work-orders", params={"near_lon": 29.0, "near_lat": 41.0, "radius_m": 500}, headers=as_user("admin-1")
    )
    assert [wo["id"] for wo in nearby.json()] == [inside["id"]]

    wo_id = inside["id"]
    assigned = await patch_work_order(api, "admin-1", wo_id, assigned_tech_uid="tech-1")
    assert assigned.json()["status"] == "ASSIGNED"
    assert (await patch_work_order(api, "tech-1", wo_id, status="IN_PROGRESS")).status_code == 200
    resolved = (await patch_work_order(api, "tech-1", wo_id, status="RESOLVED")).json()
    assert resolved["resolved_at"] is not None
    assert (await patch_work_order(api, "admin-1", wo_id, status="OPEN")).status_code == 409
    verified = (await patch_work_order(api, "op-1", wo_id, status="VERIFIED")).json()
    assert verified["status"] == "VERIFIED"
    assert verified["resolved_at"] == resolved["resolved_at"]


async def test_telemetry_batch_ingest_and_query(api):
    await create_zone(api, "op-1", "SITE-A", SQUARE_A)
    logs = [
        {"external_site_id": "SITE-A", "hardware_node_id": "N1", "event_type": "reading",
         "moisture": 31.5, "battery_volts": 3.6, "rssi": -82, "valve_open": False,
         "recorded_at": f"2026-01-01T00:0{minute}:00Z"}
        for minute in range(2)
    ]
    response = await api.post("/api/v1/logs", json=logs, headers=as_user("op-1"))
    assert response.json() == {"inserted": 2}

    rows = (await api.get("/api/v1/logs", params={"hardware_node_id": "N1"}, headers=as_user("op-1"))).json()
    assert [row["recorded_at"] for row in rows] == ["2026-01-01T00:01:00Z", "2026-01-01T00:00:00Z"]
    assert rows[0]["location"] is None


async def test_empty_log_batch_is_rejected(api):
    response = await api.post("/api/v1/logs", json=[], headers=as_user("op-1"))
    assert response.status_code == 422
