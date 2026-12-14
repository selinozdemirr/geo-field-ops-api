"""Load demo data (two zones in Gaziantep and a few work orders) into DATABASE_URL.

    python -m scripts.seed_demo

Safe to re-run: the demo users (and the technicians' locations) are upserted; zones and work
orders are added only if the demo site has no zones yet.
"""

import asyncio
import json
from datetime import UTC, datetime, timedelta

from geoalchemy2 import WKTElement
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    IncidentType,
    RoleType,
    Severity,
    UserRole,
    WorkOrder,
    WorkOrderEvent,
    WorkOrderEventType,
    WorkOrderStatus,
    Zone,
)
from app.schemas.geo import point_wkt
from app.services.work_orders import new_work_order_values, resolve_zone_id

SITE = "GZT-01"

USERS = [
    ("admin-1", "admin-1@example.com", "Demo Admin", RoleType.ADMIN),
    ("op-1", "op-1@example.com", "Demo Operatör", RoleType.OPERATOR),
    ("tech-1", "tech-1@example.com", "Demo Teknisyen 1", RoleType.TECHNICIAN),
    ("tech-2", "tech-2@example.com", "Demo Teknisyen 2", RoleType.TECHNICIAN),
]

# Last known technician positions (lon, lat): tech-1 by the northern parcel, tech-2 at the pump station.
TECHNICIAN_LOCATIONS = {
    "tech-1": (37.3640, 37.0782),
    "tech-2": (37.3935, 37.0590),
}


def _box(west: float, south: float, east: float, north: float) -> dict:
    ring = [[west, south], [east, south], [east, north], [west, north], [west, south]]
    return {"type": "Polygon", "coordinates": [ring]}


ZONES = [
    ("Kuzey Sulama Parseli", _box(37.360, 37.075, 37.375, 37.085), {"area_type": "irrigation"}),
    ("Güney Pompa Bölgesi", _box(37.385, 37.055, 37.400, 37.065), {"area_type": "pump_station"}),
]

# (lon, lat, incident, severity, status, hardware node, hours since reported)
WORK_ORDERS = [
    (37.366, 37.080, IncidentType.PIPE_BURST, Severity.CRITICAL, WorkOrderStatus.OPEN, "GZT-N-101", 3),
    (37.392, 37.060, IncidentType.PIPE_BURST, Severity.HIGH, WorkOrderStatus.OPEN, "GZT-N-204", 1),
    (37.396, 37.058, IncidentType.VALVE_STUCK, Severity.HIGH, WorkOrderStatus.ASSIGNED, "GZT-N-205", 5),
    (37.371, 37.083, IncidentType.SENSOR_DRIFT, Severity.MEDIUM, WorkOrderStatus.IN_PROGRESS, "GZT-N-112", 20),
    (37.389, 37.063, IncidentType.LOW_BATTERY, Severity.MEDIUM, WorkOrderStatus.RESOLVED, "GZT-N-210", 30),
    (37.380, 37.070, IncidentType.ROUTINE_MAINTENANCE, Severity.LOW, WorkOrderStatus.OPEN, None, 2),
]


def _history(work_order: WorkOrder) -> list[WorkOrderEvent]:
    """A plausible history that leads to the demo work order's current status."""
    t0, wo_id, status = work_order.created_at, work_order.id, work_order.status
    S, E = WorkOrderStatus, WorkOrderEventType
    events = [WorkOrderEvent(event_type=E.CREATED, actor_uid="op-1", to_status=S.OPEN, created_at=t0)]
    if status != S.OPEN:
        assigned_at = t0 + timedelta(minutes=15)
        events += [
            WorkOrderEvent(
                event_type=E.ASSIGNED, actor_uid="admin-1", assigned_tech_uid="tech-1", created_at=assigned_at
            ),
            WorkOrderEvent(
                event_type=E.STATUS_CHANGED,
                actor_uid="admin-1",
                from_status=S.OPEN,
                to_status=S.ASSIGNED,
                created_at=assigned_at,
            ),
        ]
    if status in (S.IN_PROGRESS, S.RESOLVED):
        events.append(
            WorkOrderEvent(
                event_type=E.STATUS_CHANGED,
                actor_uid="tech-1",
                from_status=S.ASSIGNED,
                to_status=S.IN_PROGRESS,
                created_at=t0 + timedelta(hours=1),
            )
        )
    if status == S.RESOLVED:
        events.append(
            WorkOrderEvent(
                event_type=E.STATUS_CHANGED,
                actor_uid="tech-1",
                from_status=S.IN_PROGRESS,
                to_status=S.RESOLVED,
                created_at=work_order.resolved_at,
            )
        )
    for event in events:
        event.work_order_id = wo_id
    return events


async def seed(session: AsyncSession) -> dict[str, int]:
    for uid, email, full_name, role in USERS:
        user = await session.get(UserRole, uid)
        if user is None:
            user = UserRole(firebase_uid=uid)
            session.add(user)
        user.email, user.full_name, user.role = email, full_name, role
        if uid in TECHNICIAN_LOCATIONS:
            user.location = WKTElement(point_wkt(*TECHNICIAN_LOCATIONS[uid]), srid=4326)
            user.location_updated_at = datetime.now(UTC)
    await session.flush()

    if await session.scalar(select(func.count()).select_from(Zone).where(Zone.external_site_id == SITE)):
        await session.commit()
        return {"users": len(USERS), "zones": 0, "work_orders": 0}

    for name, geometry, metadata in ZONES:
        session.add(
            Zone(
                external_site_id=SITE,
                owner_uid="op-1",
                name=name,
                geometry=func.ST_SetSRID(func.ST_GeomFromGeoJSON(json.dumps(geometry)), 4326),
                metadata_json=metadata,
            )
        )
    await session.flush()

    now = datetime.now(UTC)
    for lon, lat, incident_type, severity, status, node, hours_ago in WORK_ORDERS:
        wkt = point_wkt(lon, lat)
        work_order = WorkOrder(
            **new_work_order_values(
                external_site_id=SITE,
                zone_id=await resolve_zone_id(session, SITE, wkt),
                hardware_node_id=node,
                reported_by_uid="op-1",
                incident_type=incident_type,
                severity=severity,
                point_wkt=wkt,
                now=now - timedelta(hours=hours_ago),
            )
        )
        work_order.status = status
        if status != WorkOrderStatus.OPEN:
            work_order.assigned_tech_uid = "tech-1"
        if status == WorkOrderStatus.RESOLVED:
            work_order.resolved_at = now - timedelta(hours=2)
        session.add(work_order)
        await session.flush()
        session.add_all(_history(work_order))

    await session.commit()
    return {"users": len(USERS), "zones": len(ZONES), "work_orders": len(WORK_ORDERS)}


async def main() -> None:
    from app.db.session import SessionLocal, engine

    async with SessionLocal() as session:
        result = await seed(session)
    await engine.dispose()
    print(
        f"Demo data: {result['users']} users upserted, {result['zones']} zones, "
        f"{result['work_orders']} work orders added."
    )


if __name__ == "__main__":
    asyncio.run(main())
