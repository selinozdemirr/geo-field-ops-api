"""Work order creation shared by the work order and incident ingest endpoints."""

import uuid
from datetime import datetime
from typing import Any

from fastapi import HTTPException, status
from geoalchemy2 import WKTElement
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import triage
from app.models import OPEN_STATUSES, IncidentType, Severity, WorkOrder, WorkOrderStatus, Zone
from app.models.work_order import OPEN_STATUS_PREDICATE


async def resolve_zone_id(
    session: AsyncSession, external_site_id: str, point_wkt: str, zone_id: uuid.UUID | None = None
) -> uuid.UUID | None:
    """Check an explicit zone_id, or pick the smallest zone of the site that covers the point."""
    if zone_id is not None:
        site = await session.scalar(select(Zone.external_site_id).where(Zone.id == zone_id))
        if site != external_site_id:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "zone_id does not exist for this site")
        return zone_id

    point = func.ST_GeomFromText(point_wkt, 4326)
    stmt = (
        select(Zone.id)
        .where(Zone.external_site_id == external_site_id, func.ST_Covers(Zone.geometry, point))
        .order_by(func.ST_Area(Zone.geometry))
        .limit(1)
    )
    return await session.scalar(stmt)


def new_work_order_values(
    *,
    external_site_id: str,
    zone_id: uuid.UUID | None,
    hardware_node_id: str | None,
    reported_by_uid: str,
    incident_type: IncidentType,
    severity: Severity,
    point_wkt: str,
    now: datetime,
) -> dict[str, Any]:
    return {
        "external_site_id": external_site_id,
        "zone_id": zone_id,
        "hardware_node_id": hardware_node_id,
        "reported_by_uid": reported_by_uid,
        "incident_type": incident_type,
        "severity": severity,
        "status": WorkOrderStatus.OPEN,
        "location": WKTElement(point_wkt, srid=4326),
        "priority_score": triage.priority_score(incident_type, severity),
        "sla_deadline": triage.sla_deadline(severity, now),
        "created_at": now,
    }


async def open_or_get_incident(session: AsyncSession, values: dict[str, Any]) -> tuple[WorkOrder, bool]:
    """Return the open work order for (site, node, incident type), opening one if there is none.

    Safe under concurrency: the partial unique index uq_work_orders_open_incident lets only one
    insert win; the others find the winner's row on the next pass.
    """
    find_open = select(WorkOrder).where(
        WorkOrder.external_site_id == values["external_site_id"],
        WorkOrder.hardware_node_id == values["hardware_node_id"],
        WorkOrder.incident_type == values["incident_type"],
        WorkOrder.status.in_(OPEN_STATUSES),
    )
    insert_new = (
        pg_insert(WorkOrder)
        .values(**values)
        .on_conflict_do_nothing(
            index_elements=["external_site_id", "hardware_node_id", "incident_type"],
            index_where=OPEN_STATUS_PREDICATE,
        )
        .returning(WorkOrder.id)
    )
    for _ in range(3):
        if (existing := await session.scalar(find_open)) is not None:
            return existing, False
        if (new_id := await session.scalar(insert_new)) is not None:
            return await session.get(WorkOrder, new_id), True
    raise RuntimeError("Could not open or find the work order")
