import uuid
from datetime import datetime
from enum import StrEnum

from geoalchemy2 import Geography, WKBElement
from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, and_, func, text
from sqlalchemy.orm import Mapped, column_property, mapped_column

from app.models.base import Base, pg_enum


class IncidentType(StrEnum):
    PIPE_BURST = "PIPE_BURST"
    VALVE_STUCK = "VALVE_STUCK"
    LOW_BATTERY = "LOW_BATTERY"
    SENSOR_DRIFT = "SENSOR_DRIFT"
    ROUTINE_MAINTENANCE = "ROUTINE_MAINTENANCE"
    IRRIGATION_FAILURE = "IRRIGATION_FAILURE"  # soil moisture below the zone's minimum
    OVER_IRRIGATION = "OVER_IRRIGATION"  # soil moisture above the zone's maximum while the valve is open


class Severity(StrEnum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class WorkOrderStatus(StrEnum):
    OPEN = "OPEN"
    ASSIGNED = "ASSIGNED"
    IN_PROGRESS = "IN_PROGRESS"
    RESOLVED = "RESOLVED"
    VERIFIED = "VERIFIED"


OPEN_STATUSES = (WorkOrderStatus.OPEN, WorkOrderStatus.ASSIGNED, WorkOrderStatus.IN_PROGRESS)
# Literal SQL so ON CONFLICT can infer the partial unique index below.
OPEN_STATUS_PREDICATE = text("status IN ('OPEN', 'ASSIGNED', 'IN_PROGRESS')")


class WorkOrder(Base):
    __tablename__ = "work_orders"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    external_site_id: Mapped[str] = mapped_column(String(64), index=True)
    zone_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("zones.id", ondelete="SET NULL"), index=True)
    hardware_node_id: Mapped[str | None] = mapped_column(String(64), index=True)
    reported_by_uid: Mapped[str] = mapped_column(String(128))
    assigned_tech_uid: Mapped[str | None] = mapped_column(
        ForeignKey("user_roles.firebase_uid", ondelete="SET NULL"), index=True
    )
    incident_type: Mapped[IncidentType] = mapped_column(pg_enum(IncidentType, "incident_type"))
    severity: Mapped[Severity] = mapped_column(pg_enum(Severity, "severity"))
    status: Mapped[WorkOrderStatus] = mapped_column(
        pg_enum(WorkOrderStatus, "work_order_status"),
        default=WorkOrderStatus.OPEN,
        server_default=WorkOrderStatus.OPEN.value,
    )
    # geography: distances and radius queries are in metres, served by the GiST index.
    location: Mapped[WKBElement] = mapped_column(
        Geography(geometry_type="POINT", srid=4326, spatial_index=False), nullable=False
    )
    priority_score: Mapped[int] = mapped_column(Integer)
    sla_deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    location_geojson: Mapped[str] = column_property(func.ST_AsGeoJSON(location))
    # Computed by the database on every read, so it is always current and can be filtered on.
    is_sla_breached: Mapped[bool] = column_property(
        and_(status.column.in_(OPEN_STATUSES), sla_deadline.column < func.now())
    )

    __table_args__ = (
        Index("ix_work_orders_location", "location", postgresql_using="gist"),
        Index("ix_work_orders_status_priority", "status", "priority_score"),
        # At most one open work order per site, hardware node and incident type.
        Index(
            "uq_work_orders_open_incident",
            "external_site_id",
            "hardware_node_id",
            "incident_type",
            unique=True,
            postgresql_where=OPEN_STATUS_PREDICATE,
        ),
    )
