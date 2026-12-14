from datetime import datetime
from typing import Any

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from app.schemas.geo import Latitude, Longitude, parse_geojson
from app.schemas.work_order import WorkOrderRead


class TelemetryReading(BaseModel):
    external_site_id: str = Field(min_length=1, max_length=64)
    hardware_node_id: str = Field(min_length=1, max_length=64)
    event_type: str = Field(min_length=1, max_length=64)
    moisture: float | None = Field(default=None, ge=0, le=100)
    battery_volts: float | None = Field(default=None, ge=0, le=60)
    rssi: int | None = Field(default=None, ge=-200, le=0)
    valve_open: bool | None = None


class TelemetryLogCreate(TelemetryReading):
    recorded_at: AwareDatetime


class TelemetryLogRead(TelemetryReading):
    model_config = ConfigDict(from_attributes=True)

    id: int
    recorded_at: datetime
    location: dict[str, Any] | None = Field(validation_alias="location_geojson")

    _parse_location = field_validator("location", mode="before")(parse_geojson)


class TelemetryIngestResult(BaseModel):
    # Readings stored; those already stored (same site, node and recorded_at) are not counted.
    inserted: int


class IncidentIngest(TelemetryReading):
    latitude: Latitude
    longitude: Longitude
    # Defaults to the time the server receives the reading.
    recorded_at: AwareDatetime | None = None


class IncidentIngestResult(BaseModel):
    telemetry_log_id: int
    # False when the event is an ordinary reading, or an open work order already covers it.
    created: bool
    work_order: WorkOrderRead | None
    # True when this exact reading (site, node, recorded_at) was already stored: nothing was done.
    duplicate: bool = False


class TelemetryBatchItem(IncidentIngest):
    # Buffered readings must carry the time they were taken.
    recorded_at: AwareDatetime


MAX_BATCH_READINGS = 100


class TelemetryBatch(BaseModel):
    readings: list[TelemetryBatchItem] = Field(min_length=1, max_length=MAX_BATCH_READINGS)


class TelemetryBatchResult(BaseModel):
    ingested_count: int = Field(description="Readings stored by this request")
    duplicate_readings: int = Field(description="Readings already stored (a re-sent batch): skipped")
    created_work_orders: int = Field(description="Work orders opened")
    deduplicated_count: int = Field(
        description="Readings reporting an incident that an open work order already covers: no new work order"
    )
