import unittest
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from database import Base
from models import FlightBookings, User


class FlightBookingsModelTests(unittest.TestCase):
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

    def tearDown(self) -> None:
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    @staticmethod
    def _booking(**overrides) -> FlightBookings:
        values = {
            "flight_offer_id": "offer-123",
            "flight_origin": "JFK",
            "flight_destination": "LHR",
            "departure_at": datetime(2026, 8, 1, 10, tzinfo=timezone.utc),
            "arrival_at": datetime(2026, 8, 1, 20, tzinfo=timezone.utc),
            "is_one_way": True,
            "outbound_stop_count": 0,
            "is_changeable": False,
            "price": Decimal("520.75"),
            "currency": "USD",
            "status": "confirmed",
        }
        values.update(overrides)
        return FlightBookings(**values)

    def test_booking_links_to_user_and_uses_utc_creation_default(self) -> None:
        user = User(
            given_name="Avery",
            family_name="Example",
            email="avery@example.com",
            phone="+14155550123",
            city="New York",
            state_province="New York",
            country="US",
            password_hash="test-hash",
        )
        with Session(self.engine) as session:
            session.add(user)
            session.flush()
            booking = self._booking(user_id=user.id)
            session.add(booking)
            session.flush()

            self.assertEqual(booking.user_id, user.id)
            self.assertEqual(booking.price, Decimal("520.75"))
            self.assertIsNotNone(booking.created_at)

        foreign_keys = inspect(self.engine).get_foreign_keys("flight_bookings")
        self.assertEqual(foreign_keys[0]["referred_table"], "users")
        self.assertEqual(foreign_keys[0]["referred_columns"], ["id"])
        indexes = inspect(self.engine).get_indexes("flight_bookings")
        self.assertIn("ix_flight_bookings_user_id", [index["name"] for index in indexes])

    def test_round_trip_details_and_stop_counts_persist(self) -> None:
        user = User(
            given_name="Avery",
            family_name="Example",
            email="avery@example.com",
            phone="+14155550123",
            city="New York",
            state_province="New York",
            country="US",
            password_hash="test-hash",
        )
        booking = self._booking(
            is_one_way=False,
            return_departure_at=datetime(2026, 8, 8, 10, tzinfo=timezone.utc),
            return_arrival_at=datetime(2026, 8, 8, 20, tzinfo=timezone.utc),
            outbound_stop_count=1,
            return_stop_count=2,
        )

        with Session(self.engine) as session:
            session.add(user)
            session.flush()
            booking.user_id = user.id
            session.add(booking)
            session.flush()

            self.assertFalse(booking.is_one_way)
            self.assertEqual(booking.outbound_stop_count, 1)
            self.assertEqual(booking.return_stop_count, 2)
            self.assertIsNotNone(booking.return_departure_at)

    def test_booking_requires_existing_user(self) -> None:
        with Session(self.engine) as session:
            session.add(self._booking(user_id="missing-user"))

            with self.assertRaises(IntegrityError):
                session.flush()

    def test_stop_counts_cannot_be_negative(self) -> None:
        user = User(
            given_name="Avery",
            family_name="Example",
            email="avery@example.com",
            phone="+14155550123",
            city="New York",
            state_province="New York",
            country="US",
            password_hash="test-hash",
        )
        with Session(self.engine) as session:
            session.add(user)
            session.flush()
            session.add(self._booking(user_id=user.id, outbound_stop_count=-1))

            with self.assertRaises(IntegrityError):
                session.flush()


if __name__ == "__main__":
    unittest.main()
