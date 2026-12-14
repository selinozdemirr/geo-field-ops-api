"""POST /api/v1/telemetry/batch: buffered readings uploaded at once, safe to re-send."""

import pytest

from tests.integration.conftest import SQUARE_A, SQUARE_B, as_user, create_zone, patch_work_order
from tests.integration.test_device_keys import issue_key

pytestmark = pytest.mark.anyio


def reading(minute: int, **overrides) -> dict:
    return {
        "external_site_id": "SITE-A",
        "hardware_node_id": "N-1",
        "latitude": 41.0,
        "longitude": 29.0,
        "event_type": "reading",
        "moisture": 33.0,
        "battery_volts": 3.8,
        "valve_open": False,
        "recorded_at": f"2026-12-14T05:{minute:02d}:00Z",
        **overrides,
    }


@pytest.fixture
async def parcel(api) -> dict:
    return await create_zone(
        api, "op-1", "SITE-A", SQUARE_A, metadata_json={"min_moisture": 25, "max_moisture": 45}
    )


@pytest.fixture
async def device_key(api, parcel) -> str:
    response = await issue_key(api)
    assert response.status_code == 201
    return response.json()["key"]


async def send(api, readings: list[dict], *, key: str | None = None, uid: str = "op-1"):
    headers = {"X-Device-Key": key} if key else as_user(uid)
    return await api.post("/api/v1/telemetry/batch", json={"readings": readings}, headers=headers)


async def test_batch_stores_readings_opens_incidents_and_is_safe_to_resend(api, device_key):
    batch = [
        reading(0),
        reading(5, moisture=20.0),  # dry: IRRIGATION_FAILURE opened
        reading(10, moisture=19.0),  # still dry: covered by that work order
        reading(15, battery_volts=3.1),  # LOW_BATTERY opened
        reading(20, event_type="PIPE_BURST", valve_open=True),  # PIPE_BURST opened
        reading(20, event_type="PIPE_BURST", valve_open=True),  # the same reading twice in the batch
    ]
    first = await send(api, batch, key=device_key)
    assert first.status_code == 200, first.text
    assert first.json() == {
        "ingested_count": 5,
        "duplicate_readings": 1,
        "created_work_orders": 3,
        "deduplicated_count": 1,
    }

    again = await send(api, batch, key=device_key)  # the gateway never saw the response and re-sends
    assert again.json() == {
        "ingested_count": 0,
        "duplicate_readings": 6,
        "created_work_orders": 0,
        "deduplicated_count": 0,
    }

    orders = (await api.get("/api/v1/work-orders", headers=as_user("op-1"))).json()
    assert sorted(o["incident_type"] for o in orders) == ["IRRIGATION_FAILURE", "LOW_BATTERY", "PIPE_BURST"]
    assert {o["reported_by_uid"] for o in orders} == {"device:" + "_".join(device_key.split("_")[:2])}  # dk_<prefix>
    logs = (await api.get("/api/v1/logs", params={"limit": 50}, headers=as_user("op-1"))).json()
    assert len(logs) == 5


async def test_resending_old_readings_does_not_reopen_a_resolved_incident(api, device_key):
    batch = [reading(0, moisture=10.0)]
    created = await send(api, batch, key=device_key)
    assert created.json()["created_work_orders"] == 1
    [order] = (await api.get("/api/v1/work-orders", headers=as_user("op-1"))).json()
    for uid, body in [
        ("admin-1", {"assigned_tech_uid": "tech-1"}),
        ("tech-1", {"status": "IN_PROGRESS"}),
        ("tech-1", {"status": "RESOLVED"}),
    ]:
        assert (await patch_work_order(api, uid, order["id"], **body)).status_code == 200

    replay = await send(api, batch, key=device_key)
    assert replay.json()["created_work_orders"] == 0
    assert replay.json()["duplicate_readings"] == 1


async def test_readings_are_processed_oldest_first(api, parcel):
    # Out of order in the request: the oldest dry reading opens the work order and gives it its location.
    response = await send(
        api,
        [reading(2, moisture=11.0, longitude=29.002), reading(1, moisture=10.0, longitude=29.001)],
    )
    assert response.json() == {
        "ingested_count": 2,
        "duplicate_readings": 0,
        "created_work_orders": 1,
        "deduplicated_count": 1,
    }
    [order] = (await api.get("/api/v1/work-orders", headers=as_user("op-1"))).json()
    assert order["location"]["coordinates"] == [29.001, 41.0]


async def test_device_key_covers_only_its_own_node_for_the_whole_batch(api, device_key):
    response = await send(api, [reading(0), reading(1, hardware_node_id="N-2")], key=device_key)
    assert response.status_code == 403
    logs = (await api.get("/api/v1/logs", headers=as_user("op-1"))).json()
    assert logs == []  # nothing from a rejected batch is stored


async def test_users_may_send_only_for_their_sites(api, parcel):
    await create_zone(api, "op-2", "SITE-B", SQUARE_B)
    other_site = reading(1, external_site_id="SITE-B", latitude=39.93, longitude=32.85)
    assert (await send(api, [reading(0), other_site])).status_code == 403
    assert (await send(api, [reading(0), other_site], uid="admin-1")).status_code == 200
    assert (await send(api, [reading(2)], uid="tech-1")).status_code == 403


async def test_batch_size_and_timestamps_are_validated(api, parcel):
    assert (await send(api, [])).status_code == 422
    assert (await send(api, [reading(m % 60, hardware_node_id=f"N-{m}") for m in range(101)])).status_code == 422
    assert (await send(api, [reading(m % 60, hardware_node_id=f"N-{m}") for m in range(100)])).status_code == 200
    without_time = reading(0)
    del without_time["recorded_at"]
    assert (await send(api, [without_time])).status_code == 422  # buffered readings must carry their time


async def test_batch_shares_the_ingest_rate_limit(api, device_key, monkeypatch):
    from app.api import deps
    from app.core.rate_limit import RateLimiter

    monkeypatch.setattr(deps, "ingest_limiter", RateLimiter(2, window_s=60))
    assert (await send(api, [reading(0)], key=device_key)).status_code == 200
    single = await api.post("/api/v1/incidents/ingest", json=reading(1), headers={"X-Device-Key": device_key})
    assert single.status_code == 200
    limited = await send(api, [reading(2)], key=device_key)
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers
