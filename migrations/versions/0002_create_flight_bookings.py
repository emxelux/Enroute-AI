"""Create flight booking records.

Revision ID: 0002_create_flight_bookings
Revises: 0001_create_users
"""
from alembic import op
import sqlalchemy as sa


revision = "0002_create_flight_bookings"
down_revision = "0001_create_users"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "flight_bookings",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("flight_offer_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("flight_origin", sa.String(length=3), nullable=False),
        sa.Column("flight_destination", sa.String(length=3), nullable=False),
        sa.Column("departure_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("arrival_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("return_departure_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("return_arrival_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_one_way", sa.Boolean(), nullable=False),
        sa.Column("outbound_stop_count", sa.Integer(), nullable=False),
        sa.Column("return_stop_count", sa.Integer(), nullable=True),
        sa.Column("is_changeable", sa.Boolean(), nullable=False),
        sa.Column("price", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "outbound_stop_count >= 0",
            name="ck_flight_bookings_outbound_stop_count_nonnegative",
        ),
        sa.CheckConstraint(
            "return_stop_count IS NULL OR return_stop_count >= 0",
            name="ck_flight_bookings_return_stop_count_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_flight_bookings_user_id_users",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_flight_bookings_user_id", "flight_bookings", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_flight_bookings_user_id", table_name="flight_bookings")
    op.drop_table("flight_bookings")
