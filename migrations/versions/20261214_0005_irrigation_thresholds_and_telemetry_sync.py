"""irrigation incident types, zone moisture thresholds, telemetry zone and re-send safety

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-14
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_INCIDENT_TYPES = ("IRRIGATION_FAILURE", "OVER_IRRIGATION")
OLD_INCIDENT_TYPES = ("PIPE_BURST", "VALVE_STUCK", "LOW_BATTERY", "SENSOR_DRIFT", "ROUTINE_MAINTENANCE")


def _moisture_in_range(key: str) -> str:
    return (
        f"CASE jsonb_typeof(metadata_json -> '{key}') "
        f"WHEN 'number' THEN (metadata_json ->> '{key}')::numeric BETWEEN 0 AND 100 "
        f"WHEN 'null' THEN true "
        f"ELSE metadata_json -> '{key}' IS NULL END"
    )


MOISTURE_THRESHOLDS_CHECK = (
    f"({_moisture_in_range('min_moisture')}) AND ({_moisture_in_range('max_moisture')}) AND "
    "(CASE WHEN jsonb_typeof(metadata_json -> 'min_moisture') = 'number' "
    "AND jsonb_typeof(metadata_json -> 'max_moisture') = 'number' "
    "THEN (metadata_json ->> 'min_moisture')::numeric < (metadata_json ->> 'max_moisture')::numeric "
    "ELSE true END)"
)


def upgrade() -> None:
    # PostgreSQL 12+: allowed inside the migration transaction (the values are not used in it).
    for value in NEW_INCIDENT_TYPES:
        op.execute(f"ALTER TYPE incident_type ADD VALUE IF NOT EXISTS '{value}'")

    # Fails if a zone already holds invalid thresholds: fix its metadata_json first.
    op.create_check_constraint(op.f("ck_zones_moisture_thresholds"), "zones", MOISTURE_THRESHOLDS_CHECK)

    op.add_column(
        "telemetry_logs",
        sa.Column("zone_id", sa.Uuid(), sa.ForeignKey("zones.id", ondelete="SET NULL"), nullable=True),
    )
    # Existing readings: the smallest zone of their site that covers their location.
    op.execute(
        """
        UPDATE telemetry_logs AS t
        SET zone_id = (
            SELECT z.id FROM zones AS z
            WHERE z.external_site_id = t.external_site_id AND ST_Covers(z.geometry, t.location::geometry)
            ORDER BY ST_Area(z.geometry), z.id
            LIMIT 1
        )
        WHERE t.location IS NOT NULL
        """
    )
    op.create_index("ix_telemetry_logs_zone_recorded_at", "telemetry_logs", ["zone_id", "recorded_at"])

    # The same reading stored twice (a re-sent request) is a duplicate: keep the first copy.
    op.execute(
        """
        DELETE FROM telemetry_logs AS later
        USING telemetry_logs AS first
        WHERE later.external_site_id = first.external_site_id
          AND later.hardware_node_id = first.hardware_node_id
          AND later.recorded_at = first.recorded_at
          AND later.id > first.id
        """
    )
    op.create_index(
        "uq_telemetry_logs_reading",
        "telemetry_logs",
        ["external_site_id", "hardware_node_id", "recorded_at"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_telemetry_logs_reading", table_name="telemetry_logs")
    op.drop_index("ix_telemetry_logs_zone_recorded_at", table_name="telemetry_logs")
    op.drop_column("telemetry_logs", "zone_id")
    op.drop_constraint(op.f("ck_zones_moisture_thresholds"), "zones", type_="check")

    # PostgreSQL cannot drop enum values: rebuild the type. Work orders of the new types (and their
    # history, by cascade) are deleted, since the old type cannot hold them.
    new_types = ", ".join(f"'{value}'" for value in NEW_INCIDENT_TYPES)
    op.execute(f"DELETE FROM work_orders WHERE incident_type IN ({new_types})")
    op.execute("ALTER TYPE incident_type RENAME TO incident_type_old")
    old_types = ", ".join(f"'{value}'" for value in OLD_INCIDENT_TYPES)
    op.execute(f"CREATE TYPE incident_type AS ENUM ({old_types})")
    op.execute(
        "ALTER TABLE work_orders ALTER COLUMN incident_type TYPE incident_type USING incident_type::text::incident_type"
    )
    op.execute("DROP TYPE incident_type_old")
