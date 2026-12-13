import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.work_order import IncidentType, Severity, WorkOrderStatus
from app.schemas.geo import PointGeometry, parse_geojson


class WorkOrderCreate(BaseModel):
    external_site_id: str = Field(min_length=1, max_length=64)
    # Omit to resolve the zone from `location` (smallest zone of the site that covers it).
    zone_id: uuid.UUID | None = None
    hardware_node_id: str | None = Field(default=None, max_length=64)
    incident_type: IncidentType
    severity: Severity
    location: PointGeometry


class WorkOrderUpdate(BaseModel):
    status: WorkOrderStatus | None = None
    assigned_tech_uid: str | None = Field(default=None, min_length=1, max_length=128)


class WorkOrderRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    external_site_id: str
    zone_id: uuid.UUID | None
    hardware_node_id: str | None
    reported_by_uid: str
    assigned_tech_uid: str | None
    incident_type: IncidentType
    severity: Severity
    status: WorkOrderStatus
    location: dict[str, Any] = Field(validation_alias="location_geojson")
    priority_score: int
    sla_deadline: datetime
    created_at: datetime
    resolved_at: datetime | None

    _parse_location = field_validator("location", mode="before")(parse_geojson)
