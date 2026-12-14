from datetime import UTC, datetime, timedelta

import pytest

from app.core import triage
from app.models import IncidentType, RoleType, Severity, WorkOrderStatus

S = WorkOrderStatus


def test_priority_score_bounds():
    assert triage.priority_score(IncidentType.PIPE_BURST, Severity.CRITICAL) == 100
    assert triage.priority_score(IncidentType.ROUTINE_MAINTENANCE, Severity.LOW) == 10
    scores = [triage.priority_score(i, s) for i in IncidentType for s in Severity]
    assert all(0 <= score <= 100 for score in scores)


def test_sla_deadline_follows_severity():
    created = datetime(2026, 1, 1, tzinfo=UTC)
    assert triage.sla_deadline(Severity.CRITICAL, created) == created + timedelta(hours=4)
    assert triage.sla_deadline(Severity.LOW, created) == created + timedelta(days=7)


def test_every_status_has_transition_rules():
    assert set(triage.ALLOWED_TRANSITIONS) == set(WorkOrderStatus)


def test_lifecycle_transitions():
    assert triage.can_transition(S.OPEN, S.ASSIGNED)
    assert triage.can_transition(S.RESOLVED, S.VERIFIED)
    assert not triage.can_transition(S.OPEN, S.RESOLVED)
    assert not triage.can_transition(S.VERIFIED, S.OPEN)


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        (RoleType.OPERATOR, {(S.RESOLVED, S.VERIFIED)}),
        (RoleType.TECHNICIAN, {(S.ASSIGNED, S.IN_PROGRESS), (S.IN_PROGRESS, S.RESOLVED)}),
    ],
)
def test_role_transitions(role, allowed):
    every_transition = {(c, t) for c, targets in triage.ALLOWED_TRANSITIONS.items() for t in targets}
    assert {pair for pair in every_transition if triage.role_can_transition(role, *pair)} == allowed


def test_admin_may_perform_every_valid_transition():
    for current, targets in triage.ALLOWED_TRANSITIONS.items():
        assert all(triage.role_can_transition(RoleType.ADMIN, current, target) for target in targets)


def test_incident_from_event():
    assert triage.incident_from_event("PIPE_BURST") == IncidentType.PIPE_BURST
    assert triage.incident_from_event("SENSOR_DRIFT") == IncidentType.SENSOR_DRIFT
    assert triage.incident_from_event("reading") is None
    assert triage.incident_from_event("ROUTINE_MAINTENANCE") is None


def test_ingest_severity():
    assert triage.ingest_severity(IncidentType.PIPE_BURST, valve_open=True) == Severity.CRITICAL
    assert triage.ingest_severity(IncidentType.PIPE_BURST, valve_open=False) == Severity.HIGH
    assert triage.ingest_severity(IncidentType.PIPE_BURST, valve_open=None) == Severity.HIGH
    assert triage.ingest_severity(IncidentType.LOW_BATTERY, valve_open=True) == Severity.MEDIUM


@pytest.mark.parametrize(
    ("event_type", "battery_volts", "expected"),
    [
        ("reading", 3.29, IncidentType.LOW_BATTERY),  # threshold: an ordinary reading becomes an incident
        ("reading", 3.3, None),  # at the threshold: not low
        ("reading", 3.7, None),
        ("reading", None, None),  # no voltage measured
        ("LOW_BATTERY", 3.9, IncidentType.LOW_BATTERY),  # the device's own report still counts
        ("PIPE_BURST", 3.0, IncidentType.PIPE_BURST),  # a reported incident takes precedence
        ("ROUTINE_MAINTENANCE", 3.0, IncidentType.LOW_BATTERY),  # not an ingest incident, but the battery is low
    ],
)
def test_detect_incident_uses_the_battery_threshold(event_type, battery_volts, expected):
    assert triage.LOW_BATTERY_VOLTS == 3.3
    assert triage.detect_incident(event_type, battery_volts) == expected


ZONE = {"crop_type": "pistachio", "min_moisture": 25, "max_moisture": 45}


@pytest.mark.parametrize(
    ("moisture", "valve_open", "battery_volts", "zone", "expected"),
    [
        (24.9, False, 3.8, ZONE, IncidentType.IRRIGATION_FAILURE),
        (25.0, False, 3.8, ZONE, None),  # at the minimum: fine
        (45.1, True, 3.8, ZONE, IncidentType.OVER_IRRIGATION),
        (45.0, True, 3.8, ZONE, None),  # at the maximum: fine
        (60.0, False, 3.8, ZONE, None),  # wet with the valve closed (rain): no incident
        (60.0, None, 3.8, ZONE, None),
        (10.0, True, 3.8, None, None),  # no zone, no thresholds
        (10.0, True, 3.8, {"crop_type": "pistachio"}, None),
        (10.0, True, 3.8, {"max_moisture": 45}, None),  # only the bound that is set applies
        (None, True, 3.8, ZONE, None),  # no moisture measured
        (10.0, False, 3.0, ZONE, IncidentType.IRRIGATION_FAILURE),  # thresholds before low battery
        (35.0, False, 3.0, ZONE, IncidentType.LOW_BATTERY),
        (10.0, False, 3.8, {"min_moisture": True}, None),  # not a number: ignored
    ],
)
def test_zone_moisture_thresholds(moisture, valve_open, battery_volts, zone, expected):
    assert (
        triage.detect_incident(
            "reading", battery_volts, moisture=moisture, valve_open=valve_open, zone_metadata=zone
        )
        == expected
    )


def test_reported_incident_wins_over_zone_thresholds():
    incident = triage.detect_incident("VALVE_STUCK", 3.0, moisture=90, valve_open=True, zone_metadata=ZONE)
    assert incident == IncidentType.VALVE_STUCK


def test_irrigation_incident_severity_and_priority():
    assert triage.ingest_severity(IncidentType.OVER_IRRIGATION, True) == Severity.CRITICAL
    assert triage.ingest_severity(IncidentType.IRRIGATION_FAILURE, False) == Severity.HIGH
    assert triage.priority_score(IncidentType.OVER_IRRIGATION, Severity.CRITICAL) == 95
    assert triage.priority_score(IncidentType.IRRIGATION_FAILURE, Severity.HIGH) == 70
    # Reported directly by a device, too.
    assert triage.incident_from_event("OVER_IRRIGATION") == IncidentType.OVER_IRRIGATION
