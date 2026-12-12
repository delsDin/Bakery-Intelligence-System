"""forecast_actuals_and_closed_days

Revision ID: a1f8e3b92c64
Revises: f3b9c2d41a87
Create Date: 2026-12-02 23:36:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a1f8e3b92c64"
down_revision: Union[str, None] = "f3b9c2d41a87"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("shop_settings", schema=None) as batch_op:
        batch_op.add_column(sa.Column("closed_weekdays", sa.String(length=30), nullable=True))
        batch_op.add_column(sa.Column("closed_dates", sa.Text(), nullable=True))

    with op.batch_alter_table("sales_forecasts", schema=None) as batch_op:
        batch_op.add_column(sa.Column("target_start_date", sa.Date(), nullable=True))
        batch_op.add_column(sa.Column("target_end_date", sa.Date(), nullable=True))
        batch_op.add_column(sa.Column("actual_units", sa.Numeric(precision=12, scale=2), nullable=True))
        batch_op.add_column(sa.Column("actual_revenue", sa.Numeric(precision=12, scale=2), nullable=True))
        batch_op.add_column(sa.Column("actual_abs_error", sa.Numeric(precision=12, scale=2), nullable=True))
        batch_op.add_column(sa.Column("actual_pct_error", sa.Numeric(precision=8, scale=2), nullable=True))
        batch_op.add_column(sa.Column("evaluated_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.create_check_constraint(
            "ck_sales_forecasts_actual_units_non_negative",
            "actual_units IS NULL OR actual_units >= 0",
        )
        batch_op.create_check_constraint(
            "ck_sales_forecasts_actual_revenue_non_negative",
            "actual_revenue IS NULL OR actual_revenue >= 0",
        )
        batch_op.create_check_constraint(
            "ck_sales_forecasts_actual_abs_error_non_negative",
            "actual_abs_error IS NULL OR actual_abs_error >= 0",
        )
        batch_op.create_index(batch_op.f("ix_sales_forecasts_target_start_date"), ["target_start_date"], unique=False)
        batch_op.create_index(batch_op.f("ix_sales_forecasts_target_end_date"), ["target_end_date"], unique=False)
        batch_op.create_index(batch_op.f("ix_sales_forecasts_evaluated_at"), ["evaluated_at"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("sales_forecasts", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sales_forecasts_evaluated_at"))
        batch_op.drop_index(batch_op.f("ix_sales_forecasts_target_end_date"))
        batch_op.drop_index(batch_op.f("ix_sales_forecasts_target_start_date"))
        batch_op.drop_constraint("ck_sales_forecasts_actual_abs_error_non_negative", type_="check")
        batch_op.drop_constraint("ck_sales_forecasts_actual_revenue_non_negative", type_="check")
        batch_op.drop_constraint("ck_sales_forecasts_actual_units_non_negative", type_="check")
        batch_op.drop_column("evaluated_at")
        batch_op.drop_column("actual_pct_error")
        batch_op.drop_column("actual_abs_error")
        batch_op.drop_column("actual_revenue")
        batch_op.drop_column("actual_units")
        batch_op.drop_column("target_end_date")
        batch_op.drop_column("target_start_date")

    with op.batch_alter_table("shop_settings", schema=None) as batch_op:
        batch_op.drop_column("closed_dates")
        batch_op.drop_column("closed_weekdays")

