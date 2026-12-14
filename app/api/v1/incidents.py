from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from geoalchemy2 import WKTElement

from app.api.deps import Device, Principal, Reporter, ensure_site_access, forbidden
from app.core import triage
from app.core.config import settings
from app.core.rate_limit import RateLimiter
from app.db.session import SessionDep
from app.models import TelemetryLog
from app.schemas.geo import point_wkt
from app.schemas.telemetry import IncidentIngest, IncidentIngestResult
from app.schemas.work_order import WorkOrderRead
from app.services import work_orders as service

router = APIRouter(prefix="/incidents", tags=["incidents"])

# Keyed by reporter: "device:<key_prefix>" for a device key, the user's uid otherwise.
ingest_limiter = RateLimiter(settings.INGEST_RATE_LIMIT_PER_MINUTE, window_s=60)


async def rate_limited_reporter(reporter: Reporter) -> Principal | Device:
    retry_after = ingest_limiter.hit(reporter.uid)
    if retry_after is not None:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Rate limit of {ingest_limiter.limit} ingest requests per minute exceeded",
            headers={"Retry-After": str(retry_after)},
        )
    return reporter


@router.post(
    "/ingest",
    response_model=IncidentIngestResult,
    responses={
        201: {"model": IncidentIngestResult, "description": "A new work order was opened"},
        429: {"description": "Too many requests from this device key or user; see the Retry-After header"},
    },
)
async def ingest_incident(
    payload: IncidentIngest,
    response: Response,
    session: SessionDep,
    reporter: Annotated[Principal | Device, Depends(rate_limited_reporter)],
) -> IncidentIngestResult:
    """Store a telemetry reading; if it reports an incident, open a work order unless one is already open
    for the same site, hardware node and incident type (safe to retry).

    The incident is the one `event_type` names; an ordinary reading whose `battery_volts` is below the
    low-battery threshold reports LOW_BATTERY. Each device key or user may send a limited number of
    requests per minute (429 beyond it).

    Devices authenticate with the X-Device-Key header and may report only for the site and hardware
    node their key was issued for. Operators and admins may also report, for their own sites."""
    if isinstance(reporter, Device):
        if (payload.external_site_id, payload.hardware_node_id) != (
            reporter.external_site_id,
            reporter.hardware_node_id,
        ):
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
    incident_type = triage.detect_incident(payload.event_type, payload.battery_volts)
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
