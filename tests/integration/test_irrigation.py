"""Zone agronomic metadata, moisture-threshold incidents, the parcel status card and migration 0005."""

import anyio
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError

from app.models import TelemetryLog, Zone
from tests.integration.conftest import SQUARE_A, SQUARE_B, _migrate, as_user, create_zone, patch_work_order
from tests.integration.test_incident_ingest import ingest

pytestmark = pytest.mark.anyio

THRESHOLDS = {"crop_type": "pistachio", "soil_type": "clay-loam", "min_moisture": 25, "max_moisture": 45}


@pytest.fixture
async def parcel(api) -> dict:
    return await create_zone(api, "op-1", "SITE-A", SQUARE_A, metadata_json={**THRESHOLDS, "block": "K-3"})


async def patch_zone(api, uid: str, zone_id: str, **body):
    return await api.patch(f"/api/v1/zones/{zone_id}", json=body, headers=as_user(uid))


# ---- Zone metadata -------------------------------------------------------------------------------


async def test_agronomic_metadata_is_stored_with_other_keys(parcel):
    assert parcel["metadata_json"] == {**THRESHOLDS, "block": "K-3"}


@pytest.mark.parametrize(
    "metadata",
    [
        {"min_moisture": 45, "max_moisture": 25},  # min must be below max
        {"min_moisture": 30, "max_moisture": 30},
        {"max_moisture": 120},  # percent
        {"min_moisture": -1},
        {"min_moisture": "dry"},
        {"crop_type": "x" * 65},
    ],
)
async def test_invalid_thresholds_are_rejected(api, metadata):
    response = await api.post(
        "/api/v1/zones",
        json={
            "external_site_id": "SITE-A",
            "name": "bad",
            "geometry": {"type": "Polygon", "coordinates": [SQUARE_A]},
            "metadata_json": metadata,
        },
        headers=as_user("op-1"),
    )
    assert response.status_code == 422


async def test_database_rejects_invalid_thresholds_written_around_the_api(db_sessions, parcel):
    for bad in ({"min_moisture": 50, "max_moisture": 40}, {"max_moisture": "high"}, {"min_moisture": 101}):
        async with db_sessions() as session:
            with pytest.raises(IntegrityError, match="ck_zones_moisture_thresholds"):
                await session.execute(update(Zone).where(Zone.id == parcel["id"]).values(metadata_json=bad))
                await session.commit()


async def test_patch_replaces_metadata_and_renames(api, parcel):
    response = await patch_zone(api, "op-1", parcel["id"], name="Parsel K-3", metadata_json={"min_moisture": 20})
    assert response.status_code == 200
    assert response.json()["name"] == "Parsel K-3"
    assert response.json()["metadata_json"] == {"min_moisture": 20}  # whole object replaced

    only_name = await patch_zone(api, "admin-1", parcel["id"], name="K-3")
    assert only_name.json()["metadata_json"] == {"min_moisture": 20}  # untouched when not sent


async def test_patch_follows_zone_access(api, parcel):
    await create_zone(api, "op-2", "SITE-B", SQUARE_B)
    assert (await patch_zone(api, "op-2", parcel["id"], name="mine")).status_code == 403
    assert (await patch_zone(api, "tech-1", parcel["id"], name="mine")).status_code == 403
    assert (await patch_zone(api, "op-1", parcel["id"], metadata_json={"max_moisture": 101})).status_code == 422
    unknown = "00000000-0000-0000-0000-000000000000"
    assert (await patch_zone(api, "admin-1", unknown, name="x")).status_code == 404


# ---- Moisture thresholds on ingest --------------------------------------------------------------


async def test_dry_parcel_opens_one_irrigation_failure(api, parcel):
    first = await ingest(api, event_type="reading", moisture=18.0, valve_open=True)
    assert first.status_code == 201
    work_order = first.json()["work_order"]
    assert (work_order["incident_type"], work_order["severity"]) == ("IRRIGATION_FAILURE", "HIGH")
    assert work_order["priority_score"] == 70
    assert work_order["zone_id"] == parcel["id"]

    again = await ingest(api, event_type="reading", moisture=17.0, valve_open=True)
    assert (again.status_code, again.json()["created"]) == (200, False)
    assert again.json()["work_order"]["id"] == work_order["id"]


async def test_wet_parcel_with_open_valve_opens_over_irrigation(api, parcel):
    response = await ingest(api, event_type="reading", moisture=52.0, valve_open=True)
    assert response.status_code == 201
    work_order = response.json()["work_order"]
    assert (work_order["incident_type"], work_order["severity"], work_order["priority_score"]) == (
        "OVER_IRRIGATION",
        "CRITICAL",
        95,
    )


@pytest.mark.parametrize(
    ("moisture", "valve_open"),
    [
        (52.0, False),  # wet, but the valve is closed (rain): no incident
        (52.0, None),
        (45.0, True),  # at the limits: inside
        (25.0, True),
        (35.0, True),
    ],
)
async def test_readings_within_thresholds_or_with_a_closed_valve_are_only_logged(api, parcel, moisture, valve_open):
    response = await ingest(api, event_type="reading", moisture=moisture, valve_open=valve_open)
    assert (response.status_code, response.json()["work_order"]) == (200, None)


async def test_thresholds_apply_only_inside_the_zone_that_has_them(api):
    await create_zone(api, "op-1", "SITE-A", SQUARE_A)  # no thresholds
    assert (await ingest(api, event_type="reading", moisture=5.0)).json()["work_order"] is None
    outside = await ingest(api, event_type="reading", moisture=5.0, latitude=41.5, hardware_node_id="N-2")
    assert outside.json()["work_order"] is None


async def test_reported_incident_wins_and_thresholds_win_over_low_battery(api, parcel):
    burst = await ingest(api, event_type="PIPE_BURST", moisture=60.0, valve_open=True, battery_volts=3.0)
    assert burst.json()["work_order"]["incident_type"] == "PIPE_BURST"
    dry = await ingest(api, event_type="reading", moisture=10.0, battery_volts=3.0, valve_open=False)
    assert dry.json()["work_order"]["incident_type"] == "IRRIGATION_FAILURE"


async def test_updated_thresholds_take_effect_on_the_next_reading(api, parcel):
    assert (await ingest(api, event_type="reading", moisture=22.0)).json()["work_order"]["incident_type"] == (
        "IRRIGATION_FAILURE"
    )
    await patch_zone(api, "op-1", parcel["id"], metadata_json={**THRESHOLDS, "min_moisture": 15})
    calm = await ingest(api, event_type="reading", moisture=22.0, hardware_node_id="N-2")
    assert calm.json()["work_order"] is None


# ---- Re-sent readings -----------------------------------------------------------------------------


async def test_a_resent_reading_is_stored_once_and_reported_as_duplicate(api, parcel):
    reading = {"event_type": "reading", "moisture": 18.0, "recorded_at": "2026-12-14T06:00:00+03:00"}
    first = await ingest(api, **reading)
    again = await ingest(api, **reading)
    assert (first.status_code, first.json()["duplicate"]) == (201, False)
    assert again.status_code == 200
    assert again.json() == {
        "telemetry_log_id": first.json()["telemetry_log_id"],
        "created": False,
        "work_order": None,
        "duplicate": True,
    }
    logs = (await api.get("/api/v1/logs", headers=as_user("op-1"))).json()
    assert len(logs) == 1


async def test_bulk_logs_skip_readings_already_stored(api, parcel):
    rows = [
        {"external_site_id": "SITE-A", "hardware_node_id": "N-1", "event_type": "reading",
         "recorded_at": f"2026-12-14T0{h}:00:00Z"}
        for h in (1, 2, 2)
    ]
    first = await api.post("/api/v1/logs", json=rows, headers=as_user("op-1"))
    again = await api.post("/api/v1/logs", json=rows, headers=as_user("op-1"))
    assert (first.status_code, first.json()) == (201, {"inserted": 2})
    assert again.json() == {"inserted": 0}


# ---- Parcel status card ---------------------------------------------------------------------------


async def status(api, zone_id: str, uid: str = "op-1"):
    return await api.get(f"/api/v1/zones/{zone_id}/status", headers=as_user(uid))


async def test_status_card_shows_zone_latest_reading_and_open_work_orders(api, parcel):
    empty = (await status(api, parcel["id"])).json()
    assert empty["zone"]["metadata_json"]["crop_type"] == "pistachio"
    assert (empty["latest_reading"], empty["open_work_orders"]) == (None, 0)

    await ingest(api, event_type="reading", moisture=31.0, recorded_at="2026-12-14T08:00:00Z")
    await ingest(api, event_type="reading", moisture=19.0, valve_open=False, battery_volts=3.6,
                 hardware_node_id="N-2", recorded_at="2026-12-14T09:00:00Z")
    await ingest(api, event_type="reading", moisture=40.0, recorded_at="2026-12-14T07:00:00Z")  # late arrival
    await ingest(api, event_type="reading", moisture=1.0, latitude=41.5, hardware_node_id="N-9")  # outside

    card = (await status(api, parcel["id"])).json()
    assert card["latest_reading"] == {
        "hardware_node_id": "N-2",
        "moisture": 19.0,
        "battery_volts": 3.6,
        "valve_open": False,
        "recorded_at": "2026-12-14T09:00:00Z",
    }
    assert card["open_work_orders"] == 1  # N-2's IRRIGATION_FAILURE

    [order] = (await api.get("/api/v1/work-orders", headers=as_user("op-1"))).json()
    for uid, body in [
        ("admin-1", {"assigned_tech_uid": "tech-1"}),
        ("tech-1", {"status": "IN_PROGRESS"}),
        ("tech-1", {"status": "RESOLVED"}),
    ]:
        assert (await patch_work_order(api, uid, order["id"], **body)).status_code == 200
    assert (await status(api, parcel["id"])).json()["open_work_orders"] == 0  # resolved work orders do not count


async def test_status_follows_zone_access(api, parcel):
    await create_zone(api, "op-2", "SITE-B", SQUARE_B)
    assert (await status(api, parcel["id"], "admin-1")).status_code == 200
    assert (await status(api, parcel["id"], "op-2")).status_code == 403
    assert (await status(api, parcel["id"], "tech-1")).status_code == 403
    assert (await status(api, "00000000-0000-0000-0000-000000000000", "admin-1")).status_code == 404


# ---- Migration 0005 ---------------------------------------------------------------------------------


async def test_migration_links_old_readings_to_zones_and_drops_duplicates(api, db_sessions, parcel):
    await anyio.to_thread.run_sync(_migrate, "downgrade", "0004")
    async with db_sessions() as session:
        await session.execute(
            text(
                "INSERT INTO telemetry_logs (external_site_id, hardware_node_id, event_type, recorded_at, location) "
                "VALUES ('SITE-A', 'N-1', 'reading', '2026-12-01T10:00:00Z', 'SRID=4326;POINT(29 41)'), "
                "       ('SITE-A', 'N-1', 'reading', '2026-12-01T10:00:00Z', 'SRID=4326;POINT(29 41)'), "
                "       ('SITE-A', 'N-1', 'reading', '2026-12-01T11:00:00Z', 'SRID=4326;POINT(35 41)'), "
                "       ('SITE-A', 'N-1', 'reading', '2026-12-01T12:00:00Z', NULL)"
            )
        )
        await session.commit()
    await anyio.to_thread.run_sync(_migrate, "upgrade", "head")

    async with db_sessions() as session:
        rows = (await session.execute(select(TelemetryLog.recorded_at, TelemetryLog.zone_id).order_by(
            TelemetryLog.recorded_at))).all()
    assert [str(zone_id) if zone_id else None for _, zone_id in rows] == [parcel["id"], None, None]


async def test_downgrade_removes_the_new_incident_types(api, db_sessions, parcel):
    await ingest(api, event_type="reading", moisture=10.0)  # IRRIGATION_FAILURE
    await ingest(api, event_type="VALVE_STUCK", hardware_node_id="N-2")
    await anyio.to_thread.run_sync(_migrate, "downgrade", "0004")
    async with db_sessions() as session:
        kinds = (await session.scalars(text("SELECT incident_type::text FROM work_orders"))).all()
        values = (await session.scalars(text("SELECT unnest(enum_range(NULL::incident_type))::text"))).all()
    assert kinds == ["VALVE_STUCK"]
    assert "IRRIGATION_FAILURE" not in values and "OVER_IRRIGATION" not in values
    await anyio.to_thread.run_sync(_migrate, "upgrade", "head")
