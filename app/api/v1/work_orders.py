import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import Float, Numeric, func, not_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AdminOnly, AnyRole, OperatorOrAdmin, Principal, ensure_site_access, forbidden, owned_site_ids
from app.core import triage
from app.db.session import SessionDep
from app.models import (
    IncidentType,
    RoleType,
    Severity,
    UserRole,
    WorkOrder,
    WorkOrderEvent,
    WorkOrderEventType,
    WorkOrderStatus,
)
from app.schemas.user import TechnicianRecommendation
from app.schemas.work_order import WorkOrderCreate, WorkOrderEventRead, WorkOrderRead, WorkOrderUpdate
from app.services import work_orders as service

router = APIRouter(prefix="/work-orders", tags=["work-orders"])


async def _get_visible(
    session: AsyncSession, principal: Principal, work_order_id: uuid.UUID, *, for_update: bool = False
) -> WorkOrder:
    """Load a work order the caller may see: admins all, operators their sites',
    technicians those assigned to them and unassigned OPEN ones."""
    work_order = await session.get(WorkOrder, work_order_id, with_for_update=for_update)
    if work_order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Work order not found")
    if principal.role == RoleType.OPERATOR:
        await ensure_site_access(session, principal, work_order.external_site_id)
    elif principal.role == RoleType.TECHNICIAN:
        if work_order.assigned_tech_uid != principal.uid and work_order.status != WorkOrderStatus.OPEN:
            raise forbidden("This work order is not assigned to you")
    return work_order


@router.post("", response_model=WorkOrderRead, status_code=status.HTTP_201_CREATED)
async def create_work_order(
    payload: WorkOrderCreate, session: SessionDep, principal: OperatorOrAdmin
) -> WorkOrderRead:
    await ensure_site_access(session, principal, payload.external_site_id)
    point_wkt = payload.location.to_wkt()
    work_order = WorkOrder(
        **service.new_work_order_values(
            external_site_id=payload.external_site_id,
            zone_id=await service.resolve_zone_id(session, payload.external_site_id, point_wkt, payload.zone_id),
            hardware_node_id=payload.hardware_node_id,
            reported_by_uid=principal.uid,
            incident_type=payload.incident_type,
            severity=payload.severity,
            point_wkt=point_wkt,
            now=datetime.now(UTC),
        )
    )
    session.add(work_order)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "An open work order already exists for this node and incident type"
        ) from exc
    service.add_created_event(session, work_order)
    await session.commit()
    await session.refresh(work_order)
    return WorkOrderRead.model_validate(work_order)


@router.get("", response_model=list[WorkOrderRead])
async def list_work_orders(
    session: SessionDep,
    principal: AnyRole,
    external_site_id: str | None = None,
    zone_id: uuid.UUID | None = None,
    status_: Annotated[WorkOrderStatus | None, Query(alias="status")] = None,
    severity: Severity | None = None,
    incident_type: IncidentType | None = None,
    assigned_tech_uid: str | None = None,
    sla_breached: Annotated[
        bool | None, Query(description="true: open work orders past their SLA deadline; false: all others")
    ] = None,
    near_lon: Annotated[float | None, Query(ge=-180, le=180)] = None,
    near_lat: Annotated[float | None, Query(ge=-90, le=90)] = None,
    radius_m: Annotated[float, Query(gt=0, le=100_000)] = 1_000,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[WorkOrderRead]:
    if (near_lon is None) != (near_lat is None):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "near_lon and near_lat must be given together")
    nearby = near_lon is not None

    stmt = select(WorkOrder)
    if principal.role == RoleType.OPERATOR:
        stmt = stmt.where(WorkOrder.external_site_id.in_(owned_site_ids(principal.uid)))
    elif principal.role == RoleType.TECHNICIAN:
        mine = WorkOrder.assigned_tech_uid == principal.uid
        # Unassigned OPEN work orders are visible only through a nearby search.
        stmt = stmt.where(or_(mine, WorkOrder.status == WorkOrderStatus.OPEN) if nearby else mine)

    filters = {
        WorkOrder.external_site_id: external_site_id,
        WorkOrder.zone_id: zone_id,
        WorkOrder.status: status_,
        WorkOrder.severity: severity,
        WorkOrder.incident_type: incident_type,
        WorkOrder.assigned_tech_uid: assigned_tech_uid,
    }
    stmt = stmt.where(*(column == value for column, value in filters.items() if value is not None))
    if sla_breached is not None:
        stmt = stmt.where(WorkOrder.is_sla_breached if sla_breached else not_(WorkOrder.is_sla_breached))
    if nearby:
        center = func.ST_GeogFromText(f"SRID=4326;POINT({near_lon} {near_lat})")
        stmt = stmt.where(func.ST_DWithin(WorkOrder.location, center, radius_m))

    stmt = stmt.order_by(WorkOrder.priority_score.desc(), WorkOrder.sla_deadline, WorkOrder.id)
    stmt = stmt.limit(limit).offset(offset)
    return [WorkOrderRead.model_validate(wo) for wo in await session.scalars(stmt)]


@router.get("/{work_order_id}", response_model=WorkOrderRead)
async def get_work_order(work_order_id: uuid.UUID, session: SessionDep, principal: AnyRole) -> WorkOrderRead:
    return WorkOrderRead.model_validate(await _get_visible(session, principal, work_order_id))


@router.get("/{work_order_id}/events", response_model=list[WorkOrderEventRead])
async def list_work_order_events(
    work_order_id: uuid.UUID, session: SessionDep, principal: AnyRole
) -> list[WorkOrderEventRead]:
    """The work order's history, oldest first. Visible to whoever may see the work order."""
    await _get_visible(session, principal, work_order_id)
    stmt = select(WorkOrderEvent).where(WorkOrderEvent.work_order_id == work_order_id).order_by(WorkOrderEvent.id)
    return [WorkOrderEventRead.model_validate(event) for event in await session.scalars(stmt)]


@router.get("/{work_order_id}/recommended-technicians", response_model=list[TechnicianRecommendation])
async def recommend_technicians(
    work_order_id: uuid.UUID,
    session: SessionDep,
    principal: AdminOnly,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> list[TechnicianRecommendation]:
    """Technicians nearest to the work order, by geodesic distance (ST_Distance on geography, metres)
    from their last reported location. Technicians who never reported one are left out."""
    if await session.get(WorkOrder, work_order_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Work order not found")
    target = select(WorkOrder.location).where(WorkOrder.id == work_order_id).scalar_subquery()
    distance = func.ST_Distance(UserRole.location, target)
    stmt = (
        select(
            UserRole.firebase_uid,
            UserRole.email,
            UserRole.full_name,
            UserRole.location_updated_at,
            func.round(distance.cast(Numeric), 1).cast(Float).label("distance_m"),
        )
        .where(UserRole.role == RoleType.TECHNICIAN, UserRole.location.is_not(None))
        .order_by(distance, UserRole.firebase_uid)
        .limit(limit)
    )
    return [TechnicianRecommendation.model_validate(row) for row in (await session.execute(stmt)).all()]


@router.patch("/{work_order_id}", response_model=WorkOrderRead)
async def update_work_order(
    work_order_id: uuid.UUID, payload: WorkOrderUpdate, session: SessionDep, principal: AnyRole
) -> WorkOrderRead:
    work_order = await _get_visible(session, principal, work_order_id, for_update=True)
    if principal.role == RoleType.TECHNICIAN and work_order.assigned_tech_uid != principal.uid:
        raise forbidden("This work order is not assigned to you")

    if payload.assigned_tech_uid is not None:
        if not principal.is_admin:
            raise forbidden("Only admins assign technicians")
        role = await session.scalar(select(UserRole.role).where(UserRole.firebase_uid == payload.assigned_tech_uid))
        if role != RoleType.TECHNICIAN:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "assigned_tech_uid must be a technician")
        if work_order.status not in (WorkOrderStatus.OPEN, WorkOrderStatus.ASSIGNED):
            raise HTTPException(status.HTTP_409_CONFLICT, f"Cannot reassign a {work_order.status} work order")
        if payload.assigned_tech_uid != work_order.assigned_tech_uid:
            service.add_event(
                session,
                work_order.id,
                WorkOrderEventType.ASSIGNED,
                principal.uid,
                assigned_tech_uid=payload.assigned_tech_uid,
            )
        work_order.assigned_tech_uid = payload.assigned_tech_uid

    target = payload.status
    if target is None and payload.assigned_tech_uid is not None and work_order.status == WorkOrderStatus.OPEN:
        target = WorkOrderStatus.ASSIGNED

    if target is not None and target != work_order.status:
        if not triage.can_transition(work_order.status, target):
            raise HTTPException(status.HTTP_409_CONFLICT, f"Cannot move from {work_order.status} to {target}")
        if not triage.role_can_transition(principal.role, work_order.status, target):
            raise forbidden(f"A {principal.role} cannot move a work order from {work_order.status} to {target}")
        if target == WorkOrderStatus.ASSIGNED and work_order.assigned_tech_uid is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Assign a technician first")
        if target == WorkOrderStatus.OPEN:
            work_order.assigned_tech_uid = None
        if target == WorkOrderStatus.RESOLVED:
            work_order.resolved_at = datetime.now(UTC)
        elif target != WorkOrderStatus.VERIFIED:
            work_order.resolved_at = None
        service.add_event(
            session,
            work_order.id,
            WorkOrderEventType.STATUS_CHANGED,
            principal.uid,
            from_status=work_order.status,
            to_status=target,
        )
        work_order.status = target

    await session.commit()
    await session.refresh(work_order)
    return WorkOrderRead.model_validate(work_order)
