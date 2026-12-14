"""POST /api/v1/incidents/ingest: telemetry is logged, incidents open at most one open work order."""

import asyncio

import pytest

from tests.integration.conftest import SQUARE_A, as_user, create_zone, patch_work_order

pytestmark = pytest.mark.anyio


def reading(**overrides) -> dict:
    return {
        "external_site_id": "SITE-A",
        "hardware_node_id": "N-1",
        "latitude": 41.0,
        "longitude": 29.0,
        "event_type": "PIPE_BURST",
        "moisture": 88.0,
        "battery_volts": 3.7,
        "rssi": -71,
        "valve_open": True,
        **overrides,
    }


async def ingest(api, uid="op-1", **overrides):
    return await api.post("/api/v1/incidents/ingest", json=reading(**overrides), headers=as_user(uid))


async def log_count(api, node="N-1") -> int:
    rows = await api.get("/api/v1/logs", params={"hardware_node_id": node}, headers=as_user("admin-1"))
    return len(rows.json())


@pytest.fixture
async def zone(api):
    return await create_zone(api, "op-1", "SITE-A", SQUARE_A)


async def test_plain_reading_is_only_logged(api, zone):
    response = await ingest(api, event_type="reading")
    assert response.status_code == 200
    body = response.json()
    assert body["created"] is False
    assert body["work_order"] is None
    assert isinstance(body["telemetry_log_id"], int)

    [log] = (await api.get("/api/v1/logs", headers=as_user("op-1"))).json()
    assert log["location"] == {"type": "Point", "coordinates": [29.0, 41.0]}
    assert log["valve_open"] is True


async def test_incident_opens_one_work_order_per_node_and_type(api, zone):
    first = await ingest(api)
    assert first.status_code == 201
    work_order = first.json()["work_order"]
    assert first.json()["created"] is True
    assert work_order["severity"] == "CRITICAL"  # PIPE_BURST behind an open valve
    assert work_order["priority_score"] == 100
    assert work_order["zone_id"] == zone["id"]
    assert work_order["hardware_node_id"] == "N-1"
    assert work_order["status"] == "OPEN"

    again = await ingest(api, valve_open=False)
    assert again.status_code == 200
    assert again.json()["created"] is False
    assert again.json()["work_order"]["id"] == work_order["id"]
    assert await log_count(api) == 2  # every reading is logged

    other_type = (await ingest(api, event_type="LOW_BATTERY")).json()
    assert other_type["created"] is True
    assert other_type["work_order"]["severity"] == "MEDIUM"

    other_node = (await ingest(api, hardware_node_id="N-2", valve_open=False)).json()
    assert other_node["created"] is True
    assert other_node["work_order"]["severity"] == "HIGH"

    outside_zones = (await ingest(api, hardware_node_id="N-3", latitude=41.5, longitude=29.5)).json()
    assert outside_zones["work_order"]["zone_id"] is None


async def test_closed_work_order_does_not_block_a_new_one(api, zone):
    wo_id = (await ingest(api)).json()["work_order"]["id"]
    await patch_work_order(api, "admin-1", wo_id, assigned_tech_uid="tech-1")
    await patch_work_order(api, "tech-1", wo_id, status="IN_PROGRESS")
    assert (await ingest(api)).json()["work_order"]["id"] == wo_id  # still open

    await patch_work_order(api, "tech-1", wo_id, status="RESOLVED")
    reopened = (await ingest(api)).json()
    assert reopened["created"] is True
    assert reopened["work_order"]["id"] != wo_id


async def test_concurrent_ingest_opens_exactly_one_work_order(api, zone):
    responses = await asyncio.gather(*(ingest(api) for _ in range(8)))
    assert all(r.status_code in (200, 201) for r in responses), [r.text for r in responses]
    bodies = [r.json() for r in responses]
    assert sum(body["created"] for body in bodies) == 1
    assert len({body["work_order"]["id"] for body in bodies}) == 1
    assert await log_count(api) == 8


async def test_ingest_requires_site_access(api, zone):
    assert (await ingest(api, uid="op-2")).status_code == 403
    assert (await ingest(api, uid="tech-1")).status_code == 403
    assert (await ingest(api, uid="admin-1")).status_code == 201
    assert await log_count(api) == 1  # rejected readings are not logged


async def test_manual_duplicate_open_work_order_conflicts(api, zone):
    body = {"external_site_id": "SITE-A", "hardware_node_id": "N-1", "incident_type": "VALVE_STUCK",
            "severity": "HIGH", "location": {"type": "Point", "coordinates": [29.0, 41.0]}}
    assert (await api.post("/api/v1/work-orders", json=body, headers=as_user("op-1"))).status_code == 201
    assert (await api.post("/api/v1/work-orders", json=body, headers=as_user("op-1"))).status_code == 409
    assert (await ingest(api, event_type="VALVE_STUCK")).json()["created"] is False


async def test_low_battery_reading_opens_a_low_battery_work_order_once(api, zone):
    first = await ingest(api, event_type="reading", battery_volts=3.1, valve_open=False)
    assert first.status_code == 201
    work_order = first.json()["work_order"]
    assert (work_order["incident_type"], work_order["severity"]) == ("LOW_BATTERY", "MEDIUM")
    assert work_order["zone_id"] == zone["id"]  # same ST_Covers zone resolution as reported incidents

    again = await ingest(api, event_type="reading", battery_volts=3.0, valve_open=False)
    assert again.status_code == 200
    assert again.json()["created"] is False
    assert again.json()["work_order"]["id"] == work_order["id"]
    assert await log_count(api) == 2  # every reading is still logged


async def test_battery_at_the_threshold_is_only_logged(api, zone):
    response = await ingest(api, event_type="reading", battery_volts=3.3)
    assert (response.status_code, response.json()["work_order"]) == (200, None)


async def test_reported_incident_takes_precedence_over_low_battery(api, zone):
    response = await ingest(api, event_type="PIPE_BURST", battery_volts=3.0)
    assert response.json()["work_order"]["incident_type"] == "PIPE_BURST"
    low = await api.get(
        "/api/v1/work-orders", params={"incident_type": "LOW_BATTERY"}, headers=as_user("op-1")
    )
    assert low.json() == []


async def test_ingest_is_rate_limited_per_reporter(api, zone, monkeypatch):
    from app.api.v1 import incidents
    from app.core.rate_limit import RateLimiter

    monkeypatch.setattr(incidents, "ingest_limiter", RateLimiter(3, window_s=60))
    statuses = [(await ingest(api, event_type="reading")).status_code for _ in range(3)]
    assert statuses == [200, 200, 200]

    limited = await ingest(api, event_type="reading")
    assert limited.status_code == 429
    assert 1 <= int(limited.headers["Retry-After"]) <= 60
    assert "3 ingest requests per minute" in limited.json()["detail"]
    assert await log_count(api) == 3  # a rejected request writes nothing

    # Another reporter has its own budget.
    assert (await ingest(api, uid="admin-1", event_type="reading")).status_code == 200
