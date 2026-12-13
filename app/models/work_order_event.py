import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import BigInteger, DateTime, ForeignKey, Identity, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, pg_enum
from app.models.work_order import WorkOrderStatus


class WorkOrderEventType(StrEnum):
    CREATED = "CREATED"
    ASSIGNED = "ASSIGNED"  # a technician was assigned or reassigned
    STATUS_CHANGED = "STATUS_CHANGED"


class WorkOrderEvent(Base):
    """Append-only history of a work order: who created, assigned or moved it, and when."""

    __tablename__ = "work_order_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    work_order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("work_orders.id", ondelete="CASCADE"), index=True)
    event_type: Mapped[WorkOrderEventType] = mapped_column(pg_enum(WorkOrderEventType, "work_order_event_type"))
    # A user's Firebase UID, or "device:<key prefix>" for work orders opened by a device.
    actor_uid: Mapped[str] = mapped_column(String(128))
    from_status: Mapped[WorkOrderStatus | None] = mapped_column(pg_enum(WorkOrderStatus, "work_order_status"))
    to_status: Mapped[WorkOrderStatus | None] = mapped_column(pg_enum(WorkOrderStatus, "work_order_status"))
    assigned_tech_uid: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
