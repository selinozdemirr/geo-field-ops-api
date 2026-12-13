from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.user import RoleType
from app.schemas.geo import Latitude, Longitude, parse_geojson


class UserRoleUpsert(BaseModel):
    role: RoleType
    email: str | None = Field(default=None, max_length=320)
    full_name: str | None = Field(default=None, max_length=200)


class UserRoleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    firebase_uid: str
    email: str | None
    full_name: str | None
    role: RoleType
    location: dict[str, Any] | None = Field(validation_alias="location_geojson")
    location_updated_at: datetime | None

    _parse_location = field_validator("location", mode="before")(parse_geojson)


class LocationUpdate(BaseModel):
    latitude: Latitude
    longitude: Longitude


class TechnicianRecommendation(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    firebase_uid: str
    email: str | None
    full_name: str | None
    # Geodesic distance from the technician's last location to the work order, in metres.
    distance_m: float
    location_updated_at: datetime
