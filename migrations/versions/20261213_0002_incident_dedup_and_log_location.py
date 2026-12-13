"""open-incident uniqueness and telemetry location

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-13
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from geoalchemy2 import Geography

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "telemetry_logs",
        sa.Column("location", Geography("POINT", srid=4326, spatial_index=False), nullable=True),
    )
    # Fails if duplicate open work orders already exist: close them first.
    op.create_index(
        "uq_work_orders_open_incident",
        "work_orders",
        ["external_site_id", "hardware_node_id", "incident_type"],
        unique=True,
        postgresql_where=sa.text("status IN ('OPEN', 'ASSIGNED', 'IN_PROGRESS')"),
    )


def downgrade() -> None:
    op.drop_index("uq_work_orders_open_incident", table_name="work_orders")
    op.drop_column("telemetry_logs", "location")
