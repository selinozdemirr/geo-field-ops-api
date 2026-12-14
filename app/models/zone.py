import uuid
from typing import Any

from geoalchemy2 import Geometry, WKBElement
from sqlalchemy import CheckConstraint, Index, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, column_property, mapped_column

from app.models.base import Base


def _moisture_in_range(key: str) -> str:
    return (
        f"CASE jsonb_typeof(metadata_json -> '{key}') "
        f"WHEN 'number' THEN (metadata_json ->> '{key}')::numeric BETWEEN 0 AND 100 "
        f"WHEN 'null' THEN true "
        f"ELSE metadata_json -> '{key}' IS NULL END"
    )


# Soil moisture thresholds (percent) used by incident ingest: numbers in 0-100, min below max.
MOISTURE_THRESHOLDS_CHECK = (
    f"({_moisture_in_range('min_moisture')}) AND ({_moisture_in_range('max_moisture')}) AND "
    "(CASE WHEN jsonb_typeof(metadata_json -> 'min_moisture') = 'number' "
    "AND jsonb_typeof(metadata_json -> 'max_moisture') = 'number' "
    "THEN (metadata_json ->> 'min_moisture')::numeric < (metadata_json ->> 'max_moisture')::numeric "
    "ELSE true END)"
)


class Zone(Base):
    """A field area (polygon) or a fixed asset location (point), in WGS84."""

    __tablename__ = "zones"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    external_site_id: Mapped[str] = mapped_column(String(64), index=True)
    owner_uid: Mapped[str] = mapped_column(String(128), index=True)
    name: Mapped[str] = mapped_column(String(200))
    geometry: Mapped[WKBElement] = mapped_column(
        Geometry(geometry_type="GEOMETRY", srid=4326, spatial_index=False), nullable=False
    )
    # Free-form; known agronomic keys: crop_type, soil_type, min_moisture, max_moisture (see ZoneMetadata).
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )

    # Read-only GeoJSON rendering of `geometry`, loaded with the row.
    geometry_geojson: Mapped[str] = column_property(func.ST_AsGeoJSON(geometry))

    __table_args__ = (
        CheckConstraint("GeometryType(geometry) IN ('POINT', 'POLYGON', 'MULTIPOLYGON')", name="geometry_kind"),
        CheckConstraint("ST_IsValid(geometry)", name="geometry_valid"),
        CheckConstraint(MOISTURE_THRESHOLDS_CHECK, name="moisture_thresholds"),
        Index("ix_zones_geometry", "geometry", postgresql_using="gist"),
    )
