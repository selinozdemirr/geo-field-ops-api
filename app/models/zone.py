import uuid
from typing import Any

from geoalchemy2 import Geometry, WKBElement
from sqlalchemy import CheckConstraint, Index, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, column_property, mapped_column

from app.models.base import Base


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
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )

    # Read-only GeoJSON rendering of `geometry`, loaded with the row.
    geometry_geojson: Mapped[str] = column_property(func.ST_AsGeoJSON(geometry))

    __table_args__ = (
        CheckConstraint("GeometryType(geometry) IN ('POINT', 'POLYGON', 'MULTIPOLYGON')", name="geometry_kind"),
        CheckConstraint("ST_IsValid(geometry)", name="geometry_valid"),
        Index("ix_zones_geometry", "geometry", postgresql_using="gist"),
    )
