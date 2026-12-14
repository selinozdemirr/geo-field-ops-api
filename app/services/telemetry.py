"""One telemetry reading through the ingest pipeline, shared by single and batch ingest."""

from dataclasses import dataclass
from datetime import datetime

from geoalchemy2 import WKTElement
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import triage
from app.models import TelemetryLog, WorkOrder
from app.schemas.geo import point_wkt
from app.schemas.telemetry import IncidentIngest
from app.services import work_orders as service


@dataclass(frozen=True, slots=True)
class ReadingOutcome:
    telemetry_log_id: int
    duplicate: bool
    work_order: WorkOrder | None = None
    created: bool = False


async def ingest_reading(
    session: AsyncSession, reading: IncidentIngest, reporter_uid: str, now: datetime
) -> ReadingOutcome:
    """Store the reading and, if it reports an incident, open (or find) its work order.

    A reading already stored (same site, node and recorded_at: a re-sent request) is skipped
    entirely, so replaying an old reading never reopens an incident that was resolved since."""
    wkt = point_wkt(reading.longitude, reading.latitude)
    zone = await service.covering_zone(session, reading.external_site_id, wkt)
    recorded_at = reading.recorded_at or now

    log_id = await session.scalar(
        pg_insert(TelemetryLog)
        .values(
            **reading.model_dump(exclude={"latitude", "longitude", "recorded_at"}),
            recorded_at=recorded_at,
            location=WKTElement(wkt, srid=4326),
            zone_id=zone.id if zone is not None else None,
        )
        .on_conflict_do_nothing(index_elements=["external_site_id", "hardware_node_id", "recorded_at"])
        .returning(TelemetryLog.id)
    )
    if log_id is None:
        existing_id = await session.scalar(
            select(TelemetryLog.id).where(
                TelemetryLog.external_site_id == reading.external_site_id,
                TelemetryLog.hardware_node_id == reading.hardware_node_id,
                TelemetryLog.recorded_at == recorded_at,
            )
        )
        return ReadingOutcome(existing_id, duplicate=True)

    incident_type = triage.detect_incident(
        reading.event_type,
        reading.battery_volts,
        moisture=reading.moisture,
        valve_open=reading.valve_open,
        zone_metadata=zone.metadata_json if zone is not None else None,
    )
    if incident_type is None:
        return ReadingOutcome(log_id, duplicate=False)

    work_order, created = await service.open_or_get_incident(
        session,
        service.new_work_order_values(
            external_site_id=reading.external_site_id,
            zone_id=zone.id if zone is not None else None,
            hardware_node_id=reading.hardware_node_id,
            reported_by_uid=reporter_uid,
            incident_type=incident_type,
            severity=triage.ingest_severity(incident_type, reading.valve_open),
            point_wkt=wkt,
            now=now,
        ),
    )
    return ReadingOutcome(log_id, duplicate=False, work_order=work_order, created=created)
