"""Work order triage rules: severity, priority score, SLA deadline and status transitions."""

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from app.models.user import RoleType
from app.models.work_order import IncidentType, Severity, WorkOrderStatus

SEVERITY_WEIGHT: dict[Severity, int] = {
    Severity.CRITICAL: 70,
    Severity.HIGH: 50,
    Severity.MEDIUM: 30,
    Severity.LOW: 10,
}

INCIDENT_WEIGHT: dict[IncidentType, int] = {
    IncidentType.PIPE_BURST: 30,
    IncidentType.OVER_IRRIGATION: 25,
    IncidentType.VALVE_STUCK: 20,
    IncidentType.IRRIGATION_FAILURE: 20,
    IncidentType.SENSOR_DRIFT: 10,
    IncidentType.LOW_BATTERY: 5,
    IncidentType.ROUTINE_MAINTENANCE: 0,
}

SLA_WINDOW: dict[Severity, timedelta] = {
    Severity.CRITICAL: timedelta(hours=4),
    Severity.HIGH: timedelta(hours=24),
    Severity.MEDIUM: timedelta(hours=72),
    Severity.LOW: timedelta(days=7),
}

ALLOWED_TRANSITIONS: dict[WorkOrderStatus, frozenset[WorkOrderStatus]] = {
    WorkOrderStatus.OPEN: frozenset({WorkOrderStatus.ASSIGNED}),
    WorkOrderStatus.ASSIGNED: frozenset({WorkOrderStatus.IN_PROGRESS, WorkOrderStatus.OPEN}),
    WorkOrderStatus.IN_PROGRESS: frozenset({WorkOrderStatus.RESOLVED}),
    WorkOrderStatus.RESOLVED: frozenset({WorkOrderStatus.VERIFIED, WorkOrderStatus.IN_PROGRESS}),
    WorkOrderStatus.VERIFIED: frozenset(),
}

# Transitions each role may perform, within ALLOWED_TRANSITIONS.
ROLE_TRANSITIONS: dict[RoleType, frozenset[tuple[WorkOrderStatus, WorkOrderStatus]]] = {
    RoleType.ADMIN: frozenset(
        (current, target) for current, targets in ALLOWED_TRANSITIONS.items() for target in targets
    ),
    RoleType.OPERATOR: frozenset({(WorkOrderStatus.RESOLVED, WorkOrderStatus.VERIFIED)}),
    RoleType.TECHNICIAN: frozenset(
        {
            (WorkOrderStatus.ASSIGNED, WorkOrderStatus.IN_PROGRESS),
            (WorkOrderStatus.IN_PROGRESS, WorkOrderStatus.RESOLVED),
        }
    ),
}

# Below this battery voltage a reading opens a LOW_BATTERY work order, whatever its event_type says.
LOW_BATTERY_VOLTS = 3.3

# Open work orders whose SLA deadline is this close (or CRITICAL, or breached) count as "at risk".
SLA_AT_RISK_WINDOW = timedelta(hours=4)

# Severity of a work order opened automatically from telemetry.
INGEST_SEVERITY: dict[IncidentType, Severity] = {
    IncidentType.PIPE_BURST: Severity.HIGH,
    IncidentType.VALVE_STUCK: Severity.HIGH,
    IncidentType.SENSOR_DRIFT: Severity.MEDIUM,
    IncidentType.LOW_BATTERY: Severity.MEDIUM,
    # From the zone's moisture thresholds: water keeps flowing into saturated soil, or the crop goes dry.
    IncidentType.OVER_IRRIGATION: Severity.CRITICAL,
    IncidentType.IRRIGATION_FAILURE: Severity.HIGH,
}


def priority_score(incident_type: IncidentType, severity: Severity) -> int:
    """0-100, higher is more urgent."""
    return SEVERITY_WEIGHT[severity] + INCIDENT_WEIGHT[incident_type]


def sla_deadline(severity: Severity, created_at: datetime) -> datetime:
    return created_at + SLA_WINDOW[severity]


def can_transition(current: WorkOrderStatus, target: WorkOrderStatus) -> bool:
    return target in ALLOWED_TRANSITIONS[current]


def role_can_transition(role: RoleType, current: WorkOrderStatus, target: WorkOrderStatus) -> bool:
    return (current, target) in ROLE_TRANSITIONS[role]


def incident_from_event(event_type: str) -> IncidentType | None:
    """The incident a telemetry event reports, or None for ordinary readings."""
    try:
        incident_type = IncidentType(event_type)
    except ValueError:
        return None
    return incident_type if incident_type in INGEST_SEVERITY else None


def _threshold(metadata: Mapping[str, Any] | None, key: str) -> float | None:
    value = (metadata or {}).get(key)
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def detect_incident(
    event_type: str,
    battery_volts: float | None,
    *,
    moisture: float | None = None,
    valve_open: bool | None = None,
    zone_metadata: Mapping[str, Any] | None = None,
) -> IncidentType | None:
    """The one incident a reading reports, first match wins:

    1. the incident its event_type names;
    2. OVER_IRRIGATION: moisture above the zone's max_moisture while the valve is open;
    3. IRRIGATION_FAILURE: moisture below the zone's min_moisture;
    4. LOW_BATTERY: battery_volts below LOW_BATTERY_VOLTS.
    """
    if (reported := incident_from_event(event_type)) is not None:
        return reported
    if moisture is not None:
        max_moisture = _threshold(zone_metadata, "max_moisture")
        if max_moisture is not None and moisture > max_moisture and valve_open:
            return IncidentType.OVER_IRRIGATION
        min_moisture = _threshold(zone_metadata, "min_moisture")
        if min_moisture is not None and moisture < min_moisture:
            return IncidentType.IRRIGATION_FAILURE
    if battery_volts is not None and battery_volts < LOW_BATTERY_VOLTS:
        return IncidentType.LOW_BATTERY
    return None


def ingest_severity(incident_type: IncidentType, valve_open: bool | None) -> Severity:
    # A burst pipe behind an open valve keeps losing water: highest severity.
    if incident_type == IncidentType.PIPE_BURST and valve_open:
        return Severity.CRITICAL
    return INGEST_SEVERITY[incident_type]
