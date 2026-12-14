from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Body, Query, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.api.deps import OperatorOrAdmin, ensure_site_access, owned_site_ids
from app.db.session import SessionDep
from app.models import TelemetryLog
from app.schemas.telemetry import TelemetryIngestResult, TelemetryLogCreate, TelemetryLogRead

router = APIRouter(prefix="/logs", tags=["telemetry"])


@router.post("", response_model=TelemetryIngestResult, status_code=status.HTTP_201_CREATED)
async def ingest_logs(
    payload: Annotated[list[TelemetryLogCreate], Body(min_length=1, max_length=1000)],
    session: SessionDep,
    principal: OperatorOrAdmin,
) -> TelemetryIngestResult:
    for external_site_id in sorted({item.external_site_id for item in payload}):
        await ensure_site_access(session, principal, external_site_id)
    # Readings already stored (same site, node and recorded_at) are skipped: re-sending is safe.
    inserted = await session.scalars(
        pg_insert(TelemetryLog)
        .values([item.model_dump() for item in payload])
        .on_conflict_do_nothing(index_elements=["external_site_id", "hardware_node_id", "recorded_at"])
        .returning(TelemetryLog.id)
    )
    count = len(inserted.all())
    await session.commit()
    return TelemetryIngestResult(inserted=count)


@router.get("", response_model=list[TelemetryLogRead])
async def list_logs(
    session: SessionDep,
    principal: OperatorOrAdmin,
    hardware_node_id: str | None = None,
    external_site_id: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> list[TelemetryLogRead]:
    stmt = select(TelemetryLog).order_by(TelemetryLog.recorded_at.desc()).limit(limit)
    if not principal.is_admin:
        stmt = stmt.where(TelemetryLog.external_site_id.in_(owned_site_ids(principal.uid)))
    if hardware_node_id is not None:
        stmt = stmt.where(TelemetryLog.hardware_node_id == hardware_node_id)
    if external_site_id is not None:
        stmt = stmt.where(TelemetryLog.external_site_id == external_site_id)
    if since is not None:
        stmt = stmt.where(TelemetryLog.recorded_at >= since)
    if until is not None:
        stmt = stmt.where(TelemetryLog.recorded_at < until)
    return [TelemetryLogRead.model_validate(log) for log in await session.scalars(stmt)]
