"""last known user location, for nearest-technician recommendations

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-14
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from geoalchemy2 import Geography

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "user_roles", sa.Column("location", Geography("POINT", srid=4326, spatial_index=False), nullable=True)
    )
    op.add_column("user_roles", sa.Column("location_updated_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("user_roles", "location_updated_at")
    op.drop_column("user_roles", "location")
