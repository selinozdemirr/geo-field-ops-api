"""device keys and work order history

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-14
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "device_keys",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("external_site_id", sa.String(64), nullable=False),
        sa.Column("hardware_node_id", sa.String(64), nullable=False),
        sa.Column("key_prefix", sa.String(16), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_device_keys"),
        sa.UniqueConstraint("key_hash", name="uq_device_keys_key_hash"),
    )
    op.create_index("ix_device_keys_site_node", "device_keys", ["external_site_id", "hardware_node_id"])

    status = postgresql.ENUM(name="work_order_status", create_type=False)
    op.create_table(
        "work_order_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("work_order_id", sa.Uuid(), nullable=False),
        sa.Column(
            "event_type",
            postgresql.ENUM("CREATED", "ASSIGNED", "STATUS_CHANGED", name="work_order_event_type"),
            nullable=False,
        ),
        sa.Column("actor_uid", sa.String(128), nullable=False),
        sa.Column("from_status", status, nullable=True),
        sa.Column("to_status", status, nullable=True),
        sa.Column("assigned_tech_uid", sa.String(128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_work_order_events"),
        sa.ForeignKeyConstraint(
            ["work_order_id"],
            ["work_orders.id"],
            name="fk_work_order_events_work_order_id_work_orders",
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_work_order_events_work_order_id", "work_order_events", ["work_order_id"])

    # Existing work orders start their history with the one fact that is known: who opened them, and when.
    op.execute(
        "INSERT INTO work_order_events (work_order_id, event_type, actor_uid, to_status, created_at) "
        "SELECT id, 'CREATED', reported_by_uid, 'OPEN', created_at FROM work_orders"
    )


def downgrade() -> None:
    op.drop_table("work_order_events")
    op.execute("DROP TYPE IF EXISTS work_order_event_type")
    op.drop_table("device_keys")
