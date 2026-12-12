"""behavior_tracking_guest_orders_promo_links

Revision ID: 4e8b2c1a9f01
Revises: 12f4d8de29a9
Create Date: 2026-12-02 19:32:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "4e8b2c1a9f01"
down_revision: Union[str, None] = "12f4d8de29a9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "user_behavior_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("session_id", sa.String(length=100), nullable=False),
        sa.Column("customer_id", sa.Integer(), nullable=True),
        sa.Column(
            "event_type",
            sa.Enum(
                "PAGE_VIEW",
                "PRODUCT_VIEW",
                "PRODUCT_DWELL",
                "CLICK",
                "SEARCH",
                "ADD_TO_CART",
                "REMOVE_FROM_CART",
                "PROMO_LINK_VISIT",
                "CHECKOUT_START",
                "ORDER_COMPLETED",
                name="behavioreventtype",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("page_path", sa.String(length=255), nullable=True),
        sa.Column("element_id", sa.String(length=120), nullable=True),
        sa.Column("product_id", sa.Integer(), nullable=True),
        sa.Column("category_id", sa.Integer(), nullable=True),
        sa.Column("promotion_id", sa.Integer(), nullable=True),
        sa.Column("search_query", sa.String(length=200), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("scroll_depth_pct", sa.Integer(), nullable=True),
        sa.Column("referrer", sa.String(length=500), nullable=True),
        sa.Column("metadata_json", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "duration_ms IS NULL OR duration_ms >= 0",
            name="ck_behavior_duration_non_negative",
        ),
        sa.CheckConstraint(
            "scroll_depth_pct IS NULL OR (scroll_depth_pct >= 0 AND scroll_depth_pct <= 100)",
            name="ck_behavior_scroll_depth_range",
        ),
        sa.ForeignKeyConstraint(
            ["category_id"], ["categories.id"], name="fk_behavior_category_id", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"], ["customers.id"], name="fk_behavior_customer_id", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["product_id"], ["products.id"], name="fk_behavior_product_id", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["promotion_id"], ["promotions.id"], name="fk_behavior_promotion_id", ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("user_behavior_events", schema=None) as batch_op:
        batch_op.create_index("ix_behavior_product_type", ["product_id", "event_type"], unique=False)
        batch_op.create_index("ix_behavior_session_created", ["session_id", "created_at"], unique=False)
        batch_op.create_index("ix_behavior_type_created", ["event_type", "created_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_user_behavior_events_category_id"), ["category_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_user_behavior_events_created_at"), ["created_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_user_behavior_events_customer_id"), ["customer_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_user_behavior_events_event_type"), ["event_type"], unique=False)
        batch_op.create_index(batch_op.f("ix_user_behavior_events_id"), ["id"], unique=False)
        batch_op.create_index(batch_op.f("ix_user_behavior_events_product_id"), ["product_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_user_behavior_events_promotion_id"), ["promotion_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_user_behavior_events_session_id"), ["session_id"], unique=False)

    with op.batch_alter_table("orders", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("is_guest_order", sa.Boolean(), server_default="false", nullable=False)
        )
        batch_op.add_column(sa.Column("guest_access_token", sa.String(length=64), nullable=True))
        batch_op.create_index(batch_op.f("ix_orders_guest_access_token"), ["guest_access_token"], unique=True)

    with op.batch_alter_table("promotions", schema=None) as batch_op:
        batch_op.add_column(sa.Column("share_token", sa.String(length=64), nullable=True))
        batch_op.create_index(batch_op.f("ix_promotions_share_token"), ["share_token"], unique=True)


def downgrade() -> None:
    with op.batch_alter_table("promotions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_promotions_share_token"))
        batch_op.drop_column("share_token")

    with op.batch_alter_table("orders", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_orders_guest_access_token"))
        batch_op.drop_column("guest_access_token")
        batch_op.drop_column("is_guest_order")

    with op.batch_alter_table("user_behavior_events", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_user_behavior_events_session_id"))
        batch_op.drop_index(batch_op.f("ix_user_behavior_events_promotion_id"))
        batch_op.drop_index(batch_op.f("ix_user_behavior_events_product_id"))
        batch_op.drop_index(batch_op.f("ix_user_behavior_events_id"))
        batch_op.drop_index(batch_op.f("ix_user_behavior_events_event_type"))
        batch_op.drop_index(batch_op.f("ix_user_behavior_events_customer_id"))
        batch_op.drop_index(batch_op.f("ix_user_behavior_events_created_at"))
        batch_op.drop_index(batch_op.f("ix_user_behavior_events_category_id"))
        batch_op.drop_index("ix_behavior_type_created")
        batch_op.drop_index("ix_behavior_session_created")
        batch_op.drop_index("ix_behavior_product_type")

    op.drop_table("user_behavior_events")

