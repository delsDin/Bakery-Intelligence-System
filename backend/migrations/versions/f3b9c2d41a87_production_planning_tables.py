"""production_planning_tables

Revision ID: f3b9c2d41a87
Revises: d7a3f5c82e14
Create Date: 2026-12-02 23:20:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f3b9c2d41a87"
down_revision: Union[str, None] = "d7a3f5c82e14"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "production_daily_capacities",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("production_date", sa.Date(), nullable=False),
        sa.Column("max_units", sa.Integer(), nullable=False),
        sa.Column("max_batches", sa.Integer(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.CheckConstraint("max_units > 0", name="ck_production_daily_capacities_max_units_positive"),
        sa.CheckConstraint("max_batches > 0", name="ck_production_daily_capacities_max_batches_positive"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_production_daily_capacities_id"), "production_daily_capacities", ["id"], unique=False)
    op.create_index(
        op.f("ix_production_daily_capacities_production_date"),
        "production_daily_capacities",
        ["production_date"],
        unique=True,
    )

    op.create_table(
        "production_batches",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("batch_code", sa.String(length=40), nullable=False),
        sa.Column("production_date", sa.Date(), nullable=False),
        sa.Column(
            "slot",
            sa.Enum("MORNING", "AFTERNOON", "EVENING", name="productionslot", native_enum=False),
            nullable=False,
        ),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=True),
        sa.Column("assigned_user_id", sa.Integer(), nullable=True),
        sa.Column("planned_quantity", sa.Integer(), nullable=False),
        sa.Column("produced_quantity", sa.Integer(), nullable=False),
        sa.Column("waste_quantity", sa.Integer(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.Enum("PLANNED", "IN_PROGRESS", "COMPLETED", "CANCELLED", name="productionbatchstatus", native_enum=False),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.CheckConstraint("planned_quantity > 0", name="ck_production_batches_planned_quantity_positive"),
        sa.CheckConstraint("produced_quantity >= 0", name="ck_production_batches_produced_quantity_non_negative"),
        sa.CheckConstraint("waste_quantity >= 0", name="ck_production_batches_waste_quantity_non_negative"),
        sa.CheckConstraint("priority >= 1 AND priority <= 5", name="ck_production_batches_priority_range"),
        sa.ForeignKeyConstraint(["assigned_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_production_batches_assigned_user_id"), "production_batches", ["assigned_user_id"], unique=False)
    op.create_index(op.f("ix_production_batches_batch_code"), "production_batches", ["batch_code"], unique=True)
    op.create_index("ix_production_batches_date_status", "production_batches", ["production_date", "status"], unique=False)
    op.create_index(op.f("ix_production_batches_id"), "production_batches", ["id"], unique=False)
    op.create_index(op.f("ix_production_batches_order_id"), "production_batches", ["order_id"], unique=False)
    op.create_index(op.f("ix_production_batches_product_id"), "production_batches", ["product_id"], unique=False)
    op.create_index(op.f("ix_production_batches_production_date"), "production_batches", ["production_date"], unique=False)
    op.create_index(op.f("ix_production_batches_status"), "production_batches", ["status"], unique=False)

    op.create_table(
        "production_steps",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("batch_id", sa.Integer(), nullable=False),
        sa.Column("step_order", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=150), nullable=False),
        sa.Column("assigned_user_id", sa.Integer(), nullable=True),
        sa.Column(
            "status",
            sa.Enum("TODO", "IN_PROGRESS", "DONE", "SKIPPED", name="productionstepstatus", native_enum=False),
            nullable=False,
        ),
        sa.Column("estimated_minutes", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.CheckConstraint("step_order >= 1", name="ck_production_steps_order_positive"),
        sa.CheckConstraint(
            "estimated_minutes IS NULL OR estimated_minutes > 0",
            name="ck_production_steps_estimated_minutes_positive",
        ),
        sa.ForeignKeyConstraint(["assigned_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["batch_id"], ["production_batches.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("batch_id", "step_order", name="uq_production_steps_batch_order"),
    )
    op.create_index(op.f("ix_production_steps_assigned_user_id"), "production_steps", ["assigned_user_id"], unique=False)
    op.create_index(op.f("ix_production_steps_batch_id"), "production_steps", ["batch_id"], unique=False)
    op.create_index(op.f("ix_production_steps_id"), "production_steps", ["id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_production_steps_id"), table_name="production_steps")
    op.drop_index(op.f("ix_production_steps_batch_id"), table_name="production_steps")
    op.drop_index(op.f("ix_production_steps_assigned_user_id"), table_name="production_steps")
    op.drop_table("production_steps")

    op.drop_index(op.f("ix_production_batches_status"), table_name="production_batches")
    op.drop_index(op.f("ix_production_batches_production_date"), table_name="production_batches")
    op.drop_index(op.f("ix_production_batches_product_id"), table_name="production_batches")
    op.drop_index(op.f("ix_production_batches_order_id"), table_name="production_batches")
    op.drop_index(op.f("ix_production_batches_id"), table_name="production_batches")
    op.drop_index("ix_production_batches_date_status", table_name="production_batches")
    op.drop_index(op.f("ix_production_batches_batch_code"), table_name="production_batches")
    op.drop_index(op.f("ix_production_batches_assigned_user_id"), table_name="production_batches")
    op.drop_table("production_batches")

    op.drop_index(op.f("ix_production_daily_capacities_production_date"), table_name="production_daily_capacities")
    op.drop_index(op.f("ix_production_daily_capacities_id"), table_name="production_daily_capacities")
    op.drop_table("production_daily_capacities")

