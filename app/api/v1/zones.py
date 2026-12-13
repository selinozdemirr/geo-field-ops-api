import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.api.deps import OperatorOrAdmin, forbidden
from app.db.session import SessionDep
from app.models import RoleType, UserRole, Zone
from app.schemas.zone import ZoneCreate, ZoneRead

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
        metadata_json=payload.metadata_json,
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


@router.get("/{zone_id}", response_model=ZoneRead)
async def get_zone(zone_id: uuid.UUID, session: SessionDep, principal: OperatorOrAdmin) -> ZoneRead:
    zone = await session.get(Zone, zone_id)
    if zone is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Zone not found")
    if not principal.is_admin and zone.owner_uid != principal.uid:
        raise forbidden("No access to this zone")
    return ZoneRead.model_validate(zone)
