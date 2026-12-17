"""Add flight tracking identifiers and event history.

Revision ID: 0003_flight_tracking
Revises: 0002_create_flight_bookings
"""
from alembic import op
import sqlalchemy as sa


revision = "0003_flight_tracking"
down_revision = "0002_create_flight_bookings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "flight_bookings",
        sa.Column("tracking_id", sa.String(length=36), nullable=True),
    )
    op.add_column(
        "flight_bookings",
        sa.Column("provider_order_id", sa.String(length=100), nullable=True),
    )
    op.add_column(
        "flight_bookings",
        sa.Column("booking_reference", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "flight_bookings",
        sa.Column("provider_status", sa.String(length=30), nullable=True),
    )
    op.add_column(
        "flight_bookings",
        sa.Column("hold_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "flight_bookings",
        sa.Column("status_updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "flight_bookings",
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        "UPDATE flight_bookings SET tracking_id = id WHERE tracking_id IS NULL"
    )
    op.execute(
        "UPDATE flight_bookings SET updated_at = created_at WHERE updated_at IS NULL"
    )
    op.alter_column(
        "flight_bookings",
        "tracking_id",
        existing_type=sa.String(length=36),
        nullable=False,
    )
    op.alter_column(
        "flight_bookings",
        "updated_at",
        existing_type=sa.DateTime(timezone=True),
        nullable=False,
    )
    op.create_index(
        "uq_flight_bookings_tracking_id",
        "flight_bookings",
        ["tracking_id"],
        unique=True,
    )
    op.create_index(
        "uq_flight_bookings_provider_order_id",
        "flight_bookings",
        ["provider_order_id"],
        unique=True,
    )
    op.create_index(
        "ix_flight_bookings_user_status_created",
        "flight_bookings",
        ["user_id", "status", "created_at"],
    )

    op.create_table(
        "flight_booking_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tracking_id", sa.String(length=36), nullable=False),
        sa.Column("flight_booking_id", sa.String(length=36), nullable=True),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("event_type", sa.String(length=50), nullable=False),
        sa.Column("idempotency_key", sa.String(length=64), nullable=False),
        sa.Column("details", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["flight_booking_id"],
            ["flight_bookings.id"],
            name="fk_flight_booking_events_flight_booking_id_flight_bookings",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_flight_booking_events_user_id_users",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "idempotency_key",
            name="uq_flight_booking_events_idempotency_key",
        ),
    )
    op.create_index(
        "ix_flight_booking_events_tracking_id",
        "flight_booking_events",
        ["tracking_id"],
    )
    op.create_index(
        "ix_flight_booking_events_user_id",
        "flight_booking_events",
        ["user_id"],
    )
    op.create_index(
        "ix_flight_booking_events_user_created_at",
        "flight_booking_events",
        ["user_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_flight_booking_events_user_created_at",
        table_name="flight_booking_events",
    )
    op.drop_index(
        "ix_flight_booking_events_user_id",
        table_name="flight_booking_events",
    )
    op.drop_index(
        "ix_flight_booking_events_tracking_id",
        table_name="flight_booking_events",
    )
    op.drop_table("flight_booking_events")
    op.drop_index(
        "ix_flight_bookings_user_status_created",
        table_name="flight_bookings",
    )
    op.drop_index(
        "uq_flight_bookings_provider_order_id",
        table_name="flight_bookings",
    )
    op.drop_index(
        "uq_flight_bookings_tracking_id",
        table_name="flight_bookings",
    )
    op.drop_column("flight_bookings", "updated_at")
    op.drop_column("flight_bookings", "status_updated_at")
    op.drop_column("flight_bookings", "hold_expires_at")
    op.drop_column("flight_bookings", "provider_status")
    op.drop_column("flight_bookings", "booking_reference")
    op.drop_column("flight_bookings", "provider_order_id")
    op.drop_column("flight_bookings", "tracking_id")
