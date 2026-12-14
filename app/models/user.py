from datetime import datetime
from enum import StrEnum

from geoalchemy2 import Geography, WKBElement
from sqlalchemy import DateTime, String, func
from sqlalchemy.orm import Mapped, column_property, mapped_column

from app.models.base import Base, pg_enum


class RoleType(StrEnum):
    OPERATOR = "operator"
    TECHNICIAN = "technician"
    ADMIN = "admin"


class UserRole(Base):
    """Role metadata for a Firebase-authenticated user. Firebase remains the identity source."""

    __tablename__ = "user_roles"

    firebase_uid: Mapped[str] = mapped_column(String(128), primary_key=True)
    email: Mapped[str | None] = mapped_column(String(320), unique=True)
    full_name: Mapped[str | None] = mapped_column(String(200))
    role: Mapped[RoleType] = mapped_column(
        pg_enum(RoleType, "role_type"), default=RoleType.OPERATOR, server_default=RoleType.OPERATOR.value
    )
    # Last reported position (technicians in the field); geography, so ST_Distance is in metres.
    location: Mapped[WKBElement | None] = mapped_column(
        Geography(geometry_type="POINT", srid=4326, spatial_index=False)
    )
    location_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    location_geojson: Mapped[str | None] = column_property(func.ST_AsGeoJSON(location))
