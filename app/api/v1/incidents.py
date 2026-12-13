from datetime import UTC, datetime

from fastapi import APIRouter, Response, status
from geoalchemy2 import WKTElement

from app.api.deps import Device, Reporter, ensure_site_access, forbidden
from app.core import triage
from app.db.session import SessionDep
from app.models import TelemetryLog
from app.schemas.geo import point_wkt
from app.schemas.telemetry import IncidentIngest, IncidentIngestResult
from app.schemas.work_order import WorkOrderRead
from app.services import work_orders as service

router = APIRouter(prefix="/incidents", tags=["incidents"])


@router.post(
    "/ingest",
    response_model=IncidentIngestResult,
    responses={201: {"model": IncidentIngestResult, "description": "A new work order was opened"}},
)
async def ingest_incident(
    payload: IncidentIngest, response: Response, session: SessionDep, reporter: Reporter
) -> IncidentIngestResult:
    """Store a telemetry reading; if it reports an incident, open a work order unless one is already open
    for the same site, hardware node and incident type (safe to retry).

    Devices authenticate with the X-Device-Key header and may report only for the site and hardware
    node their key was issued for. Operators and admins may also report, for their own sites."""
    if isinstance(reporter, Device):
        if (payload.external_site_id, payload.hardware_node_id) != (reporter.external_site_id, reporter.hardware_node_id):
            raise forbidden("This device key is not valid for this site and hardware node")
    else:
        await ensure_site_access(session, reporter, payload.external_site_id)
    now = datetime.now(UTC)
    wkt = point_wkt(payload.longitude, payload.latitude)

    log = TelemetryLog(
        **payload.model_dump(exclude={"latitude", "longitude", "recorded_at"}),
        recorded_at=payload.recorded_at or now,
        location=WKTElement(wkt, srid=4326),
    )
    session.add(log)
    await session.flush()

    work_order, created = None, False
    incident_type = triage.incident_from_event(payload.event_type)
    if incident_type is not None:
        work_order, created = await service.open_or_get_incident(
            session,
            service.new_work_order_values(
                external_site_id=payload.external_site_id,
                zone_id=await service.resolve_zone_id(session, payload.external_site_id, wkt),
                hardware_node_id=payload.hardware_node_id,
                reported_by_uid=reporter.uid,
                incident_type=incident_type,
                severity=triage.ingest_severity(incident_type, payload.valve_open),
                point_wkt=wkt,
                now=now,
            ),
        )

    await session.commit()
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return IncidentIngestResult(
        telemetry_log_id=log.id,
        created=created,
        work_order=WorkOrderRead.model_validate(work_order) if work_order is not None else None,
    )
