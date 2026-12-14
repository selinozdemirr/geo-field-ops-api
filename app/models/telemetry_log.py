import uuid
from datetime import datetime

from geoalchemy2 import Geography, WKBElement
from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Identity, Index, SmallInteger, String, func
from sqlalchemy.orm import Mapped, column_property, mapped_column

from app.models.base import Base


class TelemetryLog(Base):
    """Append-only readings and events reported by field hardware nodes."""

    __tablename__ = "telemetry_logs"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    external_site_id: Mapped[str] = mapped_column(String(64), index=True)
    hardware_node_id: Mapped[str] = mapped_column(String(64))
    event_type: Mapped[str] = mapped_column(String(64))
    moisture: Mapped[float | None] = mapped_column(Float)
    battery_volts: Mapped[float | None] = mapped_column(Float)
    rssi: Mapped[int | None] = mapped_column(SmallInteger)
    valve_open: Mapped[bool | None] = mapped_column(Boolean)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Where the reading was taken, when the sender reports it.
    location: Mapped[WKBElement | None] = mapped_column(
        Geography(geometry_type="POINT", srid=4326, spatial_index=False)
    )

    # The zone that covers `location` (smallest one of the site), resolved on ingest.
    zone_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("zones.id", ondelete="SET NULL"))

    location_geojson: Mapped[str | None] = column_property(func.ST_AsGeoJSON(location))

    __table_args__ = (
        Index("ix_telemetry_logs_node_recorded_at", "hardware_node_id", "recorded_at"),
        Index("ix_telemetry_logs_zone_recorded_at", "zone_id", "recorded_at"),
        # A node reports one reading per timestamp: re-sent readings (offline sync retries) are skipped.
        Index(
            "uq_telemetry_logs_reading", "external_site_id", "hardware_node_id", "recorded_at", unique=True
        ),
    )
