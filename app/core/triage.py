"""Work order triage rules: severity, priority score, SLA deadline and status transitions."""

from datetime import datetime, timedelta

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
    IncidentType.VALVE_STUCK: 20,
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


def detect_incident(event_type: str, battery_volts: float | None) -> IncidentType | None:
    """The incident a reading reports: the one its event_type names, else LOW_BATTERY when the
    measured voltage is below LOW_BATTERY_VOLTS, else None."""
    incident_type = incident_from_event(event_type)
    if incident_type is None and battery_volts is not None and battery_volts < LOW_BATTERY_VOLTS:
        return IncidentType.LOW_BATTERY
    return incident_type


def ingest_severity(incident_type: IncidentType, valve_open: bool | None) -> Severity:
    # A burst pipe behind an open valve keeps losing water: highest severity.
    if incident_type == IncidentType.PIPE_BURST and valve_open:
        return Severity.CRITICAL
    return INGEST_SEVERITY[incident_type]
