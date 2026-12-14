from datetime import datetime

from geoalchemy2 import Geography, WKBElement
from sqlalchemy import BigInteger, Boolean, DateTime, Float, Identity, Index, SmallInteger, String, func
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

    location_geojson: Mapped[str | None] = column_property(func.ST_AsGeoJSON(location))

    __table_args__ = (Index("ix_telemetry_logs_node_recorded_at", "hardware_node_id", "recorded_at"),)
