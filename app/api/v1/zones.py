import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import OperatorOrAdmin, Principal, forbidden
from app.db.session import SessionDep
from app.models import OPEN_STATUSES, RoleType, TelemetryLog, UserRole, WorkOrder, Zone
from app.schemas.zone import ZoneCreate, ZoneRead, ZoneReading, ZoneStatus, ZoneUpdate

router = APIRouter(prefix="/zones", tags=["zones"])


@router.post("", response_model=ZoneRead, status_code=status.HTTP_201_CREATED)
async def create_zone(payload: ZoneCreate, session: SessionDep, principal: OperatorOrAdmin) -> ZoneRead:
    if payload.owner_uid not in (None, principal.uid) and not principal.is_admin:
        raise forbidden("Operators can only create their own zones")

    # A site has a single owner. The lock serialises concurrent first claims on the same site.
    await session.execute(select(func.pg_advisory_xact_lock(func.hashtext(payload.external_site_id))))
    site_owner = await session.scalar(
        select(Zone.owner_uid).where(Zone.external_site_id == payload.external_site_id).limit(1)
    )
    owner_uid = payload.owner_uid or (site_owner if principal.is_admin and site_owner else principal.uid)
    if site_owner is not None and site_owner != owner_uid:
        if principal.is_admin:
            raise HTTPException(status.HTTP_409_CONFLICT, "This site belongs to another owner")
        raise forbidden("This site belongs to another operator")
    if owner_uid != principal.uid:
        owner_role = await session.scalar(select(UserRole.role).where(UserRole.firebase_uid == owner_uid))
        if owner_role != RoleType.OPERATOR:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "owner_uid must be an operator")

    zone = Zone(
        external_site_id=payload.external_site_id,
        owner_uid=owner_uid,
        name=payload.name,
        geometry=func.ST_SetSRID(func.ST_GeomFromGeoJSON(payload.geometry.model_dump_json()), 4326),
        metadata_json=payload.metadata_json.to_json(),
    )
    session.add(zone)
    try:
        await session.commit()
    except IntegrityError as exc:
        # ck_zones_geometry_valid / ck_zones_geometry_kind, e.g. a self-intersecting polygon.
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Invalid zone geometry") from exc
    await session.refresh(zone)
    return ZoneRead.model_validate(zone)


@router.get("", response_model=list[ZoneRead])
async def list_zones(
    session: SessionDep,
    principal: OperatorOrAdmin,
    external_site_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ZoneRead]:
    stmt = select(Zone).order_by(Zone.name, Zone.id).limit(limit).offset(offset)
    if not principal.is_admin:
        stmt = stmt.where(Zone.owner_uid == principal.uid)
    if external_site_id is not None:
        stmt = stmt.where(Zone.external_site_id == external_site_id)
    return [ZoneRead.model_validate(zone) for zone in await session.scalars(stmt)]


async def _get_visible(session: AsyncSession, principal: Principal, zone_id: uuid.UUID) -> Zone:
    """Admins reach every zone, operators the zones they own."""
    zone = await session.get(Zone, zone_id)
    if zone is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Zone not found")
    if not principal.is_admin and zone.owner_uid != principal.uid:
        raise forbidden("No access to this zone")
    return zone


@router.get("/{zone_id}", response_model=ZoneRead)
async def get_zone(zone_id: uuid.UUID, session: SessionDep, principal: OperatorOrAdmin) -> ZoneRead:
    return ZoneRead.model_validate(await _get_visible(session, principal, zone_id))


@router.patch("/{zone_id}", response_model=ZoneRead)
async def update_zone(
    zone_id: uuid.UUID, payload: ZoneUpdate, session: SessionDep, principal: OperatorOrAdmin
) -> ZoneRead:
    """Rename the zone or replace its metadata (e.g. crop, soil and moisture thresholds).
    `metadata_json` replaces the whole object: send every key to keep."""
    zone = await _get_visible(session, principal, zone_id)
    if payload.name is not None:
        zone.name = payload.name
    if payload.metadata_json is not None:
        zone.metadata_json = payload.metadata_json.to_json()
    await session.commit()
    await session.refresh(zone)
    return ZoneRead.model_validate(zone)


@router.get("/{zone_id}/status", response_model=ZoneStatus)
async def zone_status(zone_id: uuid.UUID, session: SessionDep, principal: OperatorOrAdmin) -> ZoneStatus:
    """Everything a parcel card needs in one call: the zone (with its agronomic metadata), the latest
    reading taken inside it by any node, and how many of its work orders are open."""
    zone = await _get_visible(session, principal, zone_id)
    latest = await session.scalar(
        select(TelemetryLog)
        .where(TelemetryLog.zone_id == zone.id)
        .order_by(TelemetryLog.recorded_at.desc(), TelemetryLog.id.desc())
        .limit(1)
    )
    open_work_orders = await session.scalar(
        select(func.count()).where(WorkOrder.zone_id == zone.id, WorkOrder.status.in_(OPEN_STATUSES))
    )
    return ZoneStatus(
        zone=ZoneRead.model_validate(zone),
        latest_reading=ZoneReading.model_validate(latest) if latest is not None else None,
        open_work_orders=open_work_orders,
    )
