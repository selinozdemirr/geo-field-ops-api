from datetime import UTC, datetime

from fastapi import APIRouter

from app.api.deps import RATE_LIMITED_RESPONSE, RateLimitedReporter, ensure_can_report
from app.db.session import SessionDep
from app.schemas.telemetry import TelemetryBatch, TelemetryBatchResult
from app.services.telemetry import ingest_reading

router = APIRouter(prefix="/telemetry", tags=["telemetry"])


@router.post("/batch", response_model=TelemetryBatchResult, responses=RATE_LIMITED_RESPONSE)
async def ingest_batch(
    payload: TelemetryBatch, session: SessionDep, reporter: RateLimitedReporter
) -> TelemetryBatchResult:
    """Upload up to 100 buffered readings at once, e.g. when a field gateway gets connectivity back.

    Every reading goes through the same rules as POST /incidents/ingest, oldest first, in a single
    transaction: all are stored or none. Re-sending a batch is safe: readings already stored
    (same site, node and recorded_at) are skipped and counted in `duplicate_readings`.
    A device key may send only its own site and node; one batch counts as one request for the rate limit."""
    await ensure_can_report(session, reporter, {(r.external_site_id, r.hardware_node_id) for r in payload.readings})
    now = datetime.now(UTC)
    result = TelemetryBatchResult(ingested_count=0, duplicate_readings=0, created_work_orders=0, deduplicated_count=0)
    for reading in sorted(payload.readings, key=lambda r: r.recorded_at):
        outcome = await ingest_reading(session, reading, reporter.uid, now)
        if outcome.duplicate:
            result.duplicate_readings += 1
            continue
        result.ingested_count += 1
        if outcome.created:
            result.created_work_orders += 1
        elif outcome.work_order is not None:
            result.deduplicated_count += 1
    await session.commit()
    return result
