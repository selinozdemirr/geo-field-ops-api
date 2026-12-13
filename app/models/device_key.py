import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Index, String, func, true
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class DeviceKey(Base):
    """API key of one field hardware node. Only the SHA-256 hash of the key is stored."""

    __tablename__ = "device_keys"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    external_site_id: Mapped[str] = mapped_column(String(64))
    hardware_node_id: Mapped[str] = mapped_column(String(64))
    # The key's public start, safe to show in lists and logs to tell keys apart.
    key_prefix: Mapped[str] = mapped_column(String(16))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_device_keys_site_node", "external_site_id", "hardware_node_id"),)
