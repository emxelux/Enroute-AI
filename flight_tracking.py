"""Persistence services for authenticated flight search and booking tracking."""
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import get_engine
from models import FlightBookingEvent, FlightBookings


class FlightTrackingError(RuntimeError):
    """Raised when a flight tracking transition is invalid or conflicts."""


class HoldAlreadyInProgressError(FlightTrackingError):
    """Raised rather than risking a duplicate provider hold."""


class FlightTrackingRepository:
    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._session_factory = session_factory

    @classmethod
    def from_database(cls) -> "FlightTrackingRepository":
        return cls(lambda: Session(get_engine()))

    def record_event(
        self,
        *,
        user_id: str,
        tracking_id: str,
        event_type: str,
        details: dict | None = None,
        flight_booking_id: str | None = None,
    ) -> None:
        with self._session_factory() as session:
            self._append_event(
                session,
                user_id=user_id,
                tracking_id=tracking_id,
                event_type=event_type,
                details=details,
                flight_booking_id=flight_booking_id,
            )
            self._commit_idempotently(
                session,
                user_id,
                tracking_id,
                event_type,
                details,
            )

    def create_selected_booking(
        self,
        *,
        user_id: str,
        tracking_id: str,
        offer: Mapping,
    ) -> str:
        offer_id = offer.get("offer_id")
        if not isinstance(offer_id, str) or not offer_id:
            raise ValueError("The selected flight offer is missing its provider ID.")
        booking_values = _selected_offer_values(offer)

        with self._session_factory() as session:
            existing = session.scalar(
                select(FlightBookings).where(
                    FlightBookings.tracking_id == tracking_id
                )
            )
            if existing is not None:
                if existing.user_id != user_id:
                    raise FlightTrackingError("Flight tracking record does not belong to this user.")
                if existing.flight_offer_id != offer_id:
                    raise FlightTrackingError(
                        "A different flight offer is already selected for this search."
                    )
                return existing.id

            booking = FlightBookings(
                user_id=user_id,
                tracking_id=tracking_id,
                flight_offer_id=offer_id,
                status="selected",
                **booking_values,
            )
            session.add(booking)
            session.flush()
            details = {
                "flight_offer_id": offer_id,
                "flight_origin": booking.flight_origin,
                "flight_destination": booking.flight_destination,
                "price": str(booking.price),
                "currency": booking.currency,
            }
            self._append_event(
                session,
                user_id=user_id,
                tracking_id=tracking_id,
                flight_booking_id=booking.id,
                event_type="offer_selected",
                details=details,
            )
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                existing = session.scalar(
                    select(FlightBookings).where(
                        FlightBookings.tracking_id == tracking_id,
                        FlightBookings.user_id == user_id,
                        FlightBookings.flight_offer_id == offer_id,
                    )
                )
                if existing is None:
                    raise
                return existing.id
            return booking.id

    def begin_hold(self, *, user_id: str, tracking_id: str) -> dict:
        with self._session_factory() as session:
            booking = session.scalar(
                select(FlightBookings)
                .where(
                    FlightBookings.tracking_id == tracking_id,
                    FlightBookings.user_id == user_id,
                )
                .with_for_update()
            )
            if booking is None:
                raise FlightTrackingError("The selected flight was not found for this user.")
            if booking.status == "held":
                return _booking_summary(booking)
            if booking.status in {"hold_pending", "hold_unknown"}:
                raise HoldAlreadyInProgressError(
                    "A hold attempt is already pending; it will not be submitted again."
                )
            if booking.status != "selected":
                raise FlightTrackingError(
                    f"Cannot place a hold while the flight is in state {booking.status!r}."
                )

            booking.status = "hold_pending"
            booking.updated_at = _utc_now()
            booking.status_updated_at = booking.updated_at
            self._append_event(
                session,
                user_id=user_id,
                tracking_id=tracking_id,
                flight_booking_id=booking.id,
                event_type="hold_pending",
                details={"flight_booking_id": booking.id},
            )
            self._commit_idempotently(
                session,
                user_id,
                tracking_id,
                "hold_pending",
                {"flight_booking_id": booking.id},
            )
            return _booking_summary(booking)

    def mark_hold_created(
        self,
        *,
        user_id: str,
        tracking_id: str,
        order: Mapping,
    ) -> dict:
        order_id = order.get("id")
        if not isinstance(order_id, str) or not order_id:
            raise ValueError("Duffel returned a hold order without an order ID.")

        with self._session_factory() as session:
            booking = self._owned_booking(session, user_id, tracking_id)
            booking.status = "held"
            booking.provider_order_id = order_id
            booking.booking_reference = _optional_string(order.get("booking_reference"))
            booking.provider_status = _optional_string(order.get("status"))
            booking.hold_expires_at = _optional_datetime(order.get("expires_at"))
            booking.updated_at = _utc_now()
            booking.status_updated_at = booking.updated_at
            details = {
                "provider_order_id": order_id,
                "provider_status": booking.provider_status,
                "booking_reference": booking.booking_reference,
                "hold_expires_at": (
                    booking.hold_expires_at.isoformat()
                    if booking.hold_expires_at
                    else None
                ),
            }
            self._append_event(
                session,
                user_id=user_id,
                tracking_id=tracking_id,
                flight_booking_id=booking.id,
                event_type="hold_created",
                details=details,
            )
            self._commit_idempotently(
                session,
                user_id,
                tracking_id,
                "hold_created",
                details,
            )
            return _booking_summary(booking)

    def mark_hold_failed(
        self,
        *,
        user_id: str,
        tracking_id: str,
        failure_kind: str,
        provider_status_code: int | None = None,
        uncertain: bool = False,
    ) -> None:
        with self._session_factory() as session:
            booking = self._owned_booking(session, user_id, tracking_id)
            booking.status = "hold_unknown" if uncertain else "hold_failed"
            booking.updated_at = _utc_now()
            booking.status_updated_at = booking.updated_at
            details = {
                "failure_kind": failure_kind,
                "provider_status_code": provider_status_code,
                "outcome_uncertain": uncertain,
            }
            self._append_event(
                session,
                user_id=user_id,
                tracking_id=tracking_id,
                flight_booking_id=booking.id,
                event_type=booking.status,
                details=details,
            )
            self._commit_idempotently(
                session,
                user_id,
                tracking_id,
                booking.status,
                details,
            )

    def list_user_bookings(
        self,
        *,
        user_id: str,
        booking_reference: str | None = None,
        limit: int = 5,
    ) -> list[dict]:
        safe_limit = max(1, min(limit, 20))
        with self._session_factory() as session:
            statement = select(FlightBookings).where(
                FlightBookings.user_id == user_id
            )
            if booking_reference:
                statement = statement.where(
                    FlightBookings.booking_reference == booking_reference
                )
            statement = statement.order_by(
                FlightBookings.created_at.desc()
            ).limit(safe_limit)
            return [_booking_summary(row) for row in session.scalars(statement)]

    def refresh_order_status(
        self,
        *,
        user_id: str,
        tracking_id: str,
        order: Mapping,
    ) -> dict:
        with self._session_factory() as session:
            booking = self._owned_booking(session, user_id, tracking_id)
            new_status = _optional_string(order.get("status"))
            new_reference = (
                _optional_string(order.get("booking_reference"))
                or booking.booking_reference
            )
            new_expiry = (
                _optional_datetime(order.get("expires_at"))
                or booking.hold_expires_at
            )
            status_changed = (
                new_status is not None
                and new_status != booking.provider_status
            )
            metadata_changed = (
                new_reference != booking.booking_reference
                or new_expiry != booking.hold_expires_at
            )
            if status_changed:
                old_status = booking.provider_status
                booking.provider_status = new_status
                booking.booking_reference = new_reference
                booking.hold_expires_at = new_expiry
                details = {
                    "previous_provider_status": old_status,
                    "provider_status": new_status,
                }
                self._append_event(
                    session,
                    user_id=user_id,
                    tracking_id=tracking_id,
                    flight_booking_id=booking.id,
                    event_type="order_status_changed",
                    details=details,
                )
                self._commit_idempotently(
                    session,
                    user_id,
                    tracking_id,
                    "order_status_changed",
                    details,
                )
            elif metadata_changed:
                booking.booking_reference = new_reference
                booking.hold_expires_at = new_expiry
                booking.updated_at = _utc_now()
                session.commit()
            return _booking_summary(booking)

    def _owned_booking(
        self,
        session: Session,
        user_id: str,
        tracking_id: str,
    ) -> FlightBookings:
        booking = session.scalar(
            select(FlightBookings).where(
                FlightBookings.tracking_id == tracking_id,
                FlightBookings.user_id == user_id,
            )
        )
        if booking is None:
            raise FlightTrackingError("The selected flight was not found for this user.")
        return booking

    def _append_event(
        self,
        session: Session,
        *,
        user_id: str,
        tracking_id: str,
        event_type: str,
        details: dict | None = None,
        flight_booking_id: str | None = None,
    ) -> None:
        idempotency_key = _idempotency_key(
            user_id,
            tracking_id,
            event_type,
            details,
        )
        existing_id = session.scalar(
            select(FlightBookingEvent.id).where(
                FlightBookingEvent.idempotency_key == idempotency_key
            )
        )
        if existing_id is not None:
            return
        event = FlightBookingEvent(
            user_id=user_id,
            tracking_id=tracking_id,
            flight_booking_id=flight_booking_id,
            event_type=event_type,
            idempotency_key=idempotency_key,
            details=details,
        )
        session.add(event)

    def _commit_idempotently(
        self,
        session: Session,
        user_id: str,
        tracking_id: str,
        event_type: str,
        details: dict | None,
    ) -> None:
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            key = _idempotency_key(user_id, tracking_id, event_type, details)
            existing = session.scalar(
                select(FlightBookingEvent.id).where(
                    FlightBookingEvent.idempotency_key == key
                )
            )
            if existing is None:
                raise


def _selected_offer_values(offer: Mapping) -> dict:
    slices = offer.get("slices")
    if not isinstance(slices, list) or not slices:
        raise ValueError("The selected flight offer has no itinerary slices.")
    outbound = slices[0]
    return_slice = slices[1] if len(slices) > 1 else None
    if not isinstance(outbound, Mapping):
        raise ValueError("The selected flight offer has an invalid outbound slice.")

    origin = outbound.get("origin")
    destination = outbound.get("destination")
    if not isinstance(origin, Mapping) or not isinstance(destination, Mapping):
        raise ValueError("The selected flight offer is missing its route.")
    origin_code = origin.get("code")
    destination_code = destination.get("code")
    if (
        not isinstance(origin_code, str)
        or not re.fullmatch(r"[A-Za-z]{3}", origin_code)
        or not isinstance(destination_code, str)
        or not re.fullmatch(r"[A-Za-z]{3}", destination_code)
    ):
        raise ValueError("The selected flight offer has invalid airport codes.")

    amount = offer.get("total_amount")
    currency = offer.get("total_currency")
    try:
        price = Decimal(str(amount))
    except (InvalidOperation, ValueError):
        raise ValueError("The selected flight offer has an invalid total price.") from None
    if not price.is_finite() or price < 0:
        raise ValueError("The selected flight offer has an invalid total price.")
    if (
        not isinstance(currency, str)
        or not re.fullmatch(r"[A-Za-z]{3}", currency)
    ):
        raise ValueError("The selected flight offer has an invalid currency code.")
    is_changeable = offer.get("is_changeable", False)
    if not isinstance(is_changeable, bool):
        raise ValueError("The selected flight offer has invalid changeability data.")

    if return_slice is not None and not isinstance(return_slice, Mapping):
        raise ValueError("The selected flight offer has an invalid return slice.")
    return {
        "flight_origin": origin_code.upper(),
        "flight_destination": destination_code.upper(),
        "departure_at": _parse_offer_datetime(
            outbound.get("departure"),
            outbound.get("_departure_timezone"),
        ),
        "arrival_at": _parse_offer_datetime(
            outbound.get("arrival"),
            outbound.get("_arrival_timezone"),
        ),
        "return_departure_at": (
            _parse_offer_datetime(
                return_slice.get("departure"),
                return_slice.get("_departure_timezone"),
            )
            if return_slice
            else None
        ),
        "return_arrival_at": (
            _parse_offer_datetime(
                return_slice.get("arrival"),
                return_slice.get("_arrival_timezone"),
            )
            if return_slice
            else None
        ),
        "is_one_way": return_slice is None,
        "outbound_stop_count": _nonnegative_stop_count(outbound.get("stops")),
        "return_stop_count": (
            _nonnegative_stop_count(return_slice.get("stops"))
            if return_slice
            else None
        ),
        "is_changeable": is_changeable,
        "price": price,
        "currency": currency.upper(),
    }


def _parse_offer_datetime(value: object, timezone_name: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("The selected flight offer is missing a departure or arrival time.")
    normalized = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        raise ValueError("The selected flight offer contains an invalid date/time.") from None
    if parsed.tzinfo is None:
        if not isinstance(timezone_name, str) or not timezone_name:
            raise ValueError("The selected flight offer is missing a time zone.")
        try:
            parsed = parsed.replace(tzinfo=ZoneInfo(timezone_name))
        except ZoneInfoNotFoundError:
            raise ValueError("The selected flight offer has an unknown time zone.") from None
    return parsed.astimezone(timezone.utc)


def _nonnegative_stop_count(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("The selected flight offer has an invalid stop count.")
    return value


def _optional_string(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _optional_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    normalized = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _booking_summary(booking: FlightBookings) -> dict:
    return {
        "id": booking.id,
        "tracking_id": booking.tracking_id,
        "flight_offer_id": booking.flight_offer_id,
        "provider_order_id": booking.provider_order_id,
        "booking_reference": booking.booking_reference,
        "flight_origin": booking.flight_origin,
        "flight_destination": booking.flight_destination,
        "departure_at": booking.departure_at,
        "arrival_at": booking.arrival_at,
        "return_departure_at": booking.return_departure_at,
        "return_arrival_at": booking.return_arrival_at,
        "is_one_way": booking.is_one_way,
        "outbound_stop_count": booking.outbound_stop_count,
        "return_stop_count": booking.return_stop_count,
        "is_changeable": booking.is_changeable,
        "price": booking.price,
        "currency": booking.currency,
        "status": booking.status,
        "provider_status": booking.provider_status,
        "hold_expires_at": booking.hold_expires_at,
        "updated_at": booking.updated_at,
    }


def _idempotency_key(
    user_id: str,
    tracking_id: str,
    event_type: str,
    details: dict | None,
) -> str:
    canonical = json.dumps(details or {}, sort_keys=True, separators=(",", ":"))
    return sha256(
        f"{user_id}\0{tracking_id}\0{event_type}\0{canonical}".encode()
    ).hexdigest()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def get_flight_tracking_repository() -> FlightTrackingRepository:
    return FlightTrackingRepository.from_database()
