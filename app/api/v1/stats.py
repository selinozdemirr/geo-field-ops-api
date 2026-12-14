from fastapi import APIRouter
from sqlalchemy import and_, func, or_, select

from app.api.deps import AnyRole, work_order_scope
from app.core import triage
from app.db.session import SessionDep
from app.models import OPEN_STATUSES, Severity, WorkOrder, WorkOrderStatus
from app.schemas.stats import OperationsStats

router = APIRouter(prefix="/stats", tags=["stats"])


@router.get("", response_model=OperationsStats)
async def operations_stats(session: SessionDep, principal: AnyRole) -> OperationsStats:
    """SLA and operations counters for the caller's sites (admins: all; operators: the sites they own;
    technicians: the work orders assigned to them), computed in one query."""
    is_open = WorkOrder.status.in_(OPEN_STATUSES)
    is_resolved = WorkOrder.status.in_((WorkOrderStatus.RESOLVED, WorkOrderStatus.VERIFIED))
    at_risk = and_(
        is_open,
        or_(
            WorkOrder.severity == Severity.CRITICAL,
            WorkOrder.sla_deadline < func.now() + triage.SLA_AT_RISK_WINDOW,
        ),
    )
    stmt = select(
        func.count().filter(is_open).label("open"),
        func.count().filter(at_risk).label("sla_at_risk"),
        func.count().filter(WorkOrder.is_sla_breached).label("sla_breached"),
        func.count().filter(is_resolved).label("resolved"),
        func.count().filter(is_resolved, WorkOrder.resolved_at <= WorkOrder.sla_deadline).label("resolved_on_time"),
    ).where(work_order_scope(principal))
    row = (await session.execute(stmt)).one()

    measured = row.resolved + row.sla_breached
    compliance = round(100 * row.resolved_on_time / measured, 1) if measured else None
    return OperationsStats(**row._asdict(), sla_compliance_pct=compliance)
