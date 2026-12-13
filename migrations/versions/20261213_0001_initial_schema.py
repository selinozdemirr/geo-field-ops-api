"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-12-13
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from geoalchemy2 import Geography, Geometry
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ENUMS = {
    "role_type": ("operator", "technician", "admin"),
    "incident_type": ("PIPE_BURST", "VALVE_STUCK", "LOW_BATTERY", "SENSOR_DRIFT", "ROUTINE_MAINTENANCE"),
    "severity": ("CRITICAL", "HIGH", "MEDIUM", "LOW"),
    "work_order_status": ("OPEN", "ASSIGNED", "IN_PROGRESS", "RESOLVED", "VERIFIED"),
}


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis")
    enum = {name: postgresql.ENUM(*values, name=name) for name, values in ENUMS.items()}

    op.create_table(
        "user_roles",
        sa.Column("firebase_uid", sa.String(128), nullable=False),
        sa.Column("email", sa.String(320), nullable=True),
        sa.Column("full_name", sa.String(200), nullable=True),
        sa.Column("role", enum["role_type"], server_default="operator", nullable=False),
        sa.PrimaryKeyConstraint("firebase_uid", name="pk_user_roles"),
        sa.UniqueConstraint("email", name="uq_user_roles_email"),
    )

    op.create_table(
        "zones",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("external_site_id", sa.String(64), nullable=False),
        sa.Column("owner_uid", sa.String(128), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("geometry", Geometry("GEOMETRY", srid=4326, spatial_index=False), nullable=False),
        sa.Column("metadata_json", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_zones"),
        sa.CheckConstraint(
            "GeometryType(geometry) IN ('POINT', 'POLYGON', 'MULTIPOLYGON')", name=op.f("ck_zones_geometry_kind")
        ),
        sa.CheckConstraint("ST_IsValid(geometry)", name=op.f("ck_zones_geometry_valid")),
    )
    op.create_index("ix_zones_external_site_id", "zones", ["external_site_id"])
    op.create_index("ix_zones_owner_uid", "zones", ["owner_uid"])
    op.create_index("ix_zones_geometry", "zones", ["geometry"], postgresql_using="gist")

    op.create_table(
        "work_orders",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("external_site_id", sa.String(64), nullable=False),
        sa.Column("zone_id", sa.Uuid(), nullable=True),
        sa.Column("hardware_node_id", sa.String(64), nullable=True),
        sa.Column("reported_by_uid", sa.String(128), nullable=False),
        sa.Column("assigned_tech_uid", sa.String(128), nullable=True),
        sa.Column("incident_type", enum["incident_type"], nullable=False),
        sa.Column("severity", enum["severity"], nullable=False),
        sa.Column("status", enum["work_order_status"], server_default="OPEN", nullable=False),
        sa.Column("location", Geography("POINT", srid=4326, spatial_index=False), nullable=False),
        sa.Column("priority_score", sa.Integer(), nullable=False),
        sa.Column("sla_deadline", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_work_orders"),
        sa.ForeignKeyConstraint(
            ["zone_id"], ["zones.id"], name="fk_work_orders_zone_id_zones", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["assigned_tech_uid"],
            ["user_roles.firebase_uid"],
            name="fk_work_orders_assigned_tech_uid_user_roles",
            ondelete="SET NULL",
        ),
    )
    op.create_index("ix_work_orders_external_site_id", "work_orders", ["external_site_id"])
    op.create_index("ix_work_orders_zone_id", "work_orders", ["zone_id"])
    op.create_index("ix_work_orders_hardware_node_id", "work_orders", ["hardware_node_id"])
    op.create_index("ix_work_orders_assigned_tech_uid", "work_orders", ["assigned_tech_uid"])
    op.create_index("ix_work_orders_status_priority", "work_orders", ["status", "priority_score"])
    op.create_index("ix_work_orders_location", "work_orders", ["location"], postgresql_using="gist")

    op.create_table(
        "telemetry_logs",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("external_site_id", sa.String(64), nullable=False),
        sa.Column("hardware_node_id", sa.String(64), nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("moisture", sa.Float(), nullable=True),
        sa.Column("battery_volts", sa.Float(), nullable=True),
        sa.Column("rssi", sa.SmallInteger(), nullable=True),
        sa.Column("valve_open", sa.Boolean(), nullable=True),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_telemetry_logs"),
    )
    op.create_index("ix_telemetry_logs_external_site_id", "telemetry_logs", ["external_site_id"])
    op.create_index("ix_telemetry_logs_node_recorded_at", "telemetry_logs", ["hardware_node_id", "recorded_at"])


def downgrade() -> None:
    for table in ("telemetry_logs", "work_orders", "zones", "user_roles"):
        op.drop_table(table)
    for name in ENUMS:
        op.execute(f"DROP TYPE IF EXISTS {name}")
