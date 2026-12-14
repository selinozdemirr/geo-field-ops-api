import uuid
from datetime import datetime
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.geo import ZoneGeometry, parse_geojson

Moisture = Field(default=None, ge=0, le=100, description="Soil moisture, percent")


class ZoneMetadata(BaseModel):
    """Zone metadata: the agronomic keys below are validated, any other key is kept as given.

    When a moisture threshold is set, incident ingest compares readings taken in the zone with it."""

    model_config = ConfigDict(extra="allow")

    crop_type: str | None = Field(default=None, max_length=64, examples=["pistachio"])
    soil_type: str | None = Field(default=None, max_length=64, examples=["clay-loam"])
    min_moisture: float | None = Moisture
    max_moisture: float | None = Moisture

    @model_validator(mode="after")
    def _min_below_max(self) -> Self:
        if self.min_moisture is not None and self.max_moisture is not None and self.min_moisture >= self.max_moisture:
            raise ValueError("min_moisture must be below max_moisture")
        return self

    def to_json(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


class ZoneCreate(BaseModel):
    external_site_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    geometry: ZoneGeometry
    metadata_json: ZoneMetadata = Field(default_factory=ZoneMetadata)
    # Admins only: create the zone on behalf of this operator. Defaults to the caller,
    # or for admins to the site's current owner.
    owner_uid: str | None = Field(default=None, min_length=1, max_length=128)


class ZoneRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    external_site_id: str
    owner_uid: str
    name: str
    geometry: dict[str, Any] = Field(validation_alias="geometry_geojson")
    metadata_json: dict[str, Any]

    _parse_geometry = field_validator("geometry", mode="before")(parse_geojson)


class ZoneUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    # Replaces the whole metadata object (send every key to keep).
    metadata_json: ZoneMetadata | None = None


class ZoneReading(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    hardware_node_id: str
    moisture: float | None
    battery_volts: float | None
    valve_open: bool | None
    recorded_at: datetime


class ZoneStatus(BaseModel):
    """A parcel card in one call: the zone, its latest reading and its open work orders."""

    zone: ZoneRead
    latest_reading: ZoneReading | None = Field(description="Latest reading taken in the zone, from any node")
    open_work_orders: int = Field(description="Work orders of the zone in OPEN, ASSIGNED or IN_PROGRESS")
