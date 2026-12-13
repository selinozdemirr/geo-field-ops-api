from enum import StrEnum

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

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
