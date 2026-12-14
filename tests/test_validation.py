import pytest
from pydantic import ValidationError

from app.schemas.telemetry import IncidentIngest, TelemetryLogCreate
from app.schemas.work_order import WorkOrderCreate
from app.schemas.zone import ZoneCreate

SQUARE = [[29.0, 41.0], [29.01, 41.0], [29.01, 41.01], [29.0, 41.01], [29.0, 41.0]]
READING = {"external_site_id": "S1", "hardware_node_id": "N1", "event_type": "PIPE_BURST"}


def test_zone_accepts_polygon_and_point():
    ZoneCreate(external_site_id="S1", name="Block A", geometry={"type": "Polygon", "coordinates": [SQUARE]})
    ZoneCreate(external_site_id="S1", name="Pump", geometry={"type": "Point", "coordinates": [29.0, 41.0]})


def test_zone_rejects_unclosed_ring():
    with pytest.raises(ValidationError, match="closed"):
        ZoneCreate(external_site_id="S1", name="A", geometry={"type": "Polygon", "coordinates": [SQUARE[:-1]]})


def test_zone_rejects_unsupported_geometry_type():
    with pytest.raises(ValidationError):
        ZoneCreate(external_site_id="S1", name="A", geometry={"type": "LineString", "coordinates": SQUARE})


def test_work_order_rejects_out_of_range_coordinates():
    with pytest.raises(ValidationError):
        WorkOrderCreate(
            external_site_id="S1",
            incident_type="PIPE_BURST",
            severity="HIGH",
            location={"type": "Point", "coordinates": [200.0, 41.0]},
        )


def test_telemetry_requires_timezone_aware_timestamp():
    with pytest.raises(ValidationError):
        TelemetryLogCreate(**READING, recorded_at="2026-01-01T00:00:00")


def test_incident_ingest_validates_coordinates_and_defaults_timestamp():
    ingest = IncidentIngest(**READING, latitude=41.0, longitude=29.0)
    assert ingest.recorded_at is None
    with pytest.raises(ValidationError):
        IncidentIngest(**READING, latitude=95.0, longitude=29.0)


def test_zone_metadata_validates_agronomic_keys_and_keeps_others():
    from pydantic import ValidationError

    from app.schemas.zone import ZoneMetadata

    metadata = ZoneMetadata(crop_type="pistachio", min_moisture="25", max_moisture=45, block="K-3", note=None)
    assert metadata.to_json() == {"crop_type": "pistachio", "min_moisture": 25.0, "max_moisture": 45.0, "block": "K-3"}
    for bad in ({"min_moisture": 45, "max_moisture": 45}, {"max_moisture": 100.5}, {"soil_type": "s" * 65}):
        with pytest.raises(ValidationError):
            ZoneMetadata(**bad)
