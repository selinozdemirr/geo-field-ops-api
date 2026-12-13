import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.geo import ZoneGeometry, parse_geojson


class ZoneCreate(BaseModel):
    external_site_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    geometry: ZoneGeometry
    metadata_json: dict[str, Any] = Field(default_factory=dict)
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
