from datetime import UTC, datetime

from fastapi import APIRouter, Response, status

from app.api.deps import RATE_LIMITED_RESPONSE, RateLimitedReporter, ensure_can_report
from app.db.session import SessionDep
from app.schemas.telemetry import IncidentIngest, IncidentIngestResult
from app.schemas.work_order import WorkOrderRead
from app.services.telemetry import ingest_reading

router = APIRouter(prefix="/incidents", tags=["incidents"])


@router.post(
    "/ingest",
    response_model=IncidentIngestResult,
    responses={201: {"model": IncidentIngestResult, "description": "A new work order was opened"}}
    | RATE_LIMITED_RESPONSE,
)
async def ingest_incident(
    payload: IncidentIngest, response: Response, session: SessionDep, reporter: RateLimitedReporter
) -> IncidentIngestResult:
    """Store a telemetry reading; if it reports an incident, open a work order unless one is already open
    for the same site, hardware node and incident type (safe to retry).

    The incident is, first match wins: the one `event_type` names; OVER_IRRIGATION when the reading's
    zone has a `max_moisture` that `moisture` exceeds while the valve is open; IRRIGATION_FAILURE when
    `moisture` is below the zone's `min_moisture`; LOW_BATTERY when `battery_volts` is below 3.3.
    A reading already stored (same site, node and `recorded_at`) is skipped: `duplicate: true`.

    Devices authenticate with the X-Device-Key header and may report only for the site and hardware
    node their key was issued for. Operators and admins may also report, for their own sites. Each
    device key or user may send a limited number of requests per minute (429 beyond it)."""
    await ensure_can_report(session, reporter, {(payload.external_site_id, payload.hardware_node_id)})
    outcome = await ingest_reading(session, payload, reporter.uid, datetime.now(UTC))
    await session.commit()
    response.status_code = status.HTTP_201_CREATED if outcome.created else status.HTTP_200_OK
    return IncidentIngestResult(
        telemetry_log_id=outcome.telemetry_log_id,
        created=outcome.created,
        work_order=WorkOrderRead.model_validate(outcome.work_order) if outcome.work_order is not None else None,
        duplicate=outcome.duplicate,
    )
