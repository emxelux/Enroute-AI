import unittest
from decimal import Decimal

from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from database import Base
from flight_tracking import (
    FlightTrackingError,
    FlightTrackingRepository,
    HoldAlreadyInProgressError,
)
from models import FlightBookingEvent, User


def _offer() -> dict:
    return {
        "offer_id": "off_123",
        "total_amount": "120.00",
        "total_currency": "USD",
        "is_changeable": True,
        "slices": [
            {
                "origin": {"code": "SFO"},
                "destination": {"code": "JFK"},
                "departure": "2027-01-15T08:00:00",
                "arrival": "2027-01-15T16:00:00",
                "_departure_timezone": "America/Los_Angeles",
                "_arrival_timezone": "America/New_York",
                "stops": 1,
            },
            {
                "origin": {"code": "JFK"},
                "destination": {"code": "SFO"},
                "departure": "2027-01-20T10:00:00",
                "arrival": "2027-01-20T14:00:00",
                "_departure_timezone": "America/New_York",
                "_arrival_timezone": "America/Los_Angeles",
                "stops": 0,
            },
        ],
    }


class FlightTrackingRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record) -> None:
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)
        self.repo = FlightTrackingRepository(
            lambda: Session(self.engine, expire_on_commit=False)
        )
        self.user_id = self._create_user("avery@example.com")
        self.other_user_id = self._create_user("other@example.com")

    def tearDown(self) -> None:
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def _create_user(self, email: str) -> str:
        user = User(
            given_name="Avery",
            family_name="Example",
            email=email,
            phone="+14155550123",
            city="New York",
            state_province="New York",
            country="US",
            password_hash="test-hash",
        )
        with Session(self.engine) as session:
            session.add(user)
            session.flush()
            user_id = user.id
            session.commit()
        return user_id

    def _create_booking(self, tracking_id: str = "tracking-1") -> str:
        return self.repo.create_selected_booking(
            user_id=self.user_id,
            tracking_id=tracking_id,
            offer=_offer(),
        )

    def test_records_search_events_idempotently(self) -> None:
        details = {"origin": "SFO", "destination": "JFK", "result_count": 2}

        self.repo.record_event(
            user_id=self.user_id,
            tracking_id="tracking-1",
            event_type="search_completed",
            details=details,
        )
        self.repo.record_event(
            user_id=self.user_id,
            tracking_id="tracking-1",
            event_type="search_completed",
            details=details,
        )

        with Session(self.engine) as session:
            count = session.scalar(
                select(func.count()).select_from(FlightBookingEvent)
            )
        self.assertEqual(count, 1)

    def test_persists_selection_hold_and_changed_provider_status(self) -> None:
        booking_id = self._create_booking()
        selected = self.repo.list_user_bookings(user_id=self.user_id)[0]
        self.assertEqual(selected["id"], booking_id)
        self.assertEqual(selected["status"], "selected")
        self.assertEqual(selected["flight_origin"], "SFO")
        self.assertEqual(selected["flight_destination"], "JFK")
        self.assertEqual(selected["price"], Decimal("120.00"))
        self.assertEqual(selected["departure_at"].hour, 16)
        self.assertEqual(selected["return_stop_count"], 0)

        pending = self.repo.begin_hold(
            user_id=self.user_id,
            tracking_id="tracking-1",
        )
        self.assertEqual(pending["status"], "hold_pending")
        with self.assertRaises(HoldAlreadyInProgressError):
            self.repo.begin_hold(user_id=self.user_id, tracking_id="tracking-1")

        held = self.repo.mark_hold_created(
            user_id=self.user_id,
            tracking_id="tracking-1",
            order={
                "id": "ord_123",
                "booking_reference": "ABC123",
                "status": "pending",
                "expires_at": "2027-01-15T12:00:00Z",
            },
        )
        self.assertEqual(held["status"], "held")
        self.assertEqual(held["provider_order_id"], "ord_123")
        self.assertEqual(held["provider_status"], "pending")

        updated = self.repo.refresh_order_status(
            user_id=self.user_id,
            tracking_id="tracking-1",
            order={
                "id": "ord_123",
                "booking_reference": "ABC123",
                "status": "confirmed",
            },
        )
        self.assertEqual(updated["provider_status"], "confirmed")

        with Session(self.engine) as session:
            event_types = list(
                session.scalars(
                    select(FlightBookingEvent.event_type).order_by(
                        FlightBookingEvent.created_at,
                        FlightBookingEvent.event_type,
                    )
                )
            )
        self.assertIn("offer_selected", event_types)
        self.assertIn("hold_pending", event_types)
        self.assertIn("hold_created", event_types)
        self.assertIn("order_status_changed", event_types)

    def test_reads_and_updates_are_scoped_to_the_owner(self) -> None:
        self._create_booking()

        self.assertEqual(self.repo.list_user_bookings(user_id=self.other_user_id), [])
        with self.assertRaises(FlightTrackingError):
            self.repo.begin_hold(
                user_id=self.other_user_id,
                tracking_id="tracking-1",
            )

    def test_selection_event_does_not_store_passenger_payload(self) -> None:
        offer = _offer()
        offer["passengers"] = [{
            "id": "passenger-provider-id",
            "email": "private@example.com",
        }]
        self.repo.create_selected_booking(
            user_id=self.user_id,
            tracking_id="tracking-private",
            offer=offer,
        )

        with Session(self.engine) as session:
            event = session.scalar(
                select(FlightBookingEvent).where(
                    FlightBookingEvent.tracking_id == "tracking-private"
                )
            )

        self.assertIsNotNone(event)
        self.assertNotIn("passengers", event.details)
        self.assertNotIn("private@example.com", str(event.details))

    def test_negative_return_stop_count_is_rejected(self) -> None:
        invalid_offer = _offer()
        invalid_offer["slices"][1]["stops"] = -1

        with self.assertRaises(ValueError):
            self.repo.create_selected_booking(
                user_id=self.user_id,
                tracking_id="tracking-invalid",
                offer=invalid_offer,
            )


if __name__ == "__main__":
    unittest.main()
