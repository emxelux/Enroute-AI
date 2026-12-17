import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from langchain_core.messages import HumanMessage

from agents import flight_agent, supervisor


def _saved_booking() -> dict:
    return {
        "id": "booking-1",
        "tracking_id": "tracking-1",
        "provider_order_id": "ord_123",
        "booking_reference": "ABC123",
        "flight_origin": "SFO",
        "flight_destination": "JFK",
        "departure_at": datetime(2027, 1, 15, 16, tzinfo=timezone.utc),
        "status": "held",
        "provider_status": "pending",
        "hold_expires_at": None,
    }


class FlightStatusNodeTests(unittest.TestCase):
    def test_status_query_refreshes_only_the_authenticated_users_booking(self) -> None:
        repository = Mock()
        repository.list_user_bookings.return_value = [_saved_booking()]
        refreshed = {**_saved_booking(), "provider_status": "confirmed"}
        repository.refresh_order_status.return_value = refreshed
        state = {
            "user_id": "user-1",
            "flight_management_action": "status",
            "flight_booking_reference": "ABC123",
        }
        order = {
            "id": "ord_123",
            "booking_reference": "ABC123",
            "status": "confirmed",
        }

        with (
            patch.object(
                flight_agent,
                "get_flight_tracking_repository",
                return_value=repository,
            ),
            patch.object(flight_agent, "get_flight_order", return_value=order) as get_order,
        ):
            result = flight_agent.flight_status_node(state)

        repository.list_user_bookings.assert_called_once_with(
            user_id="user-1",
            booking_reference="ABC123",
            limit=1,
        )
        get_order.assert_called_once_with("ord_123")
        repository.refresh_order_status.assert_called_once_with(
            user_id="user-1",
            tracking_id="tracking-1",
            order=order,
        )
        self.assertIn("confirmed", result.update["messages"][0].content)
        self.assertIn("SFO to JFK", result.update["messages"][0].content)

    def test_history_query_does_not_make_provider_calls(self) -> None:
        repository = Mock()
        repository.list_user_bookings.return_value = [_saved_booking()]
        state = {"user_id": "user-1", "flight_management_action": "history"}

        with (
            patch.object(
                flight_agent,
                "get_flight_tracking_repository",
                return_value=repository,
            ),
            patch.object(flight_agent, "get_flight_order") as get_order,
        ):
            result = flight_agent.flight_status_node(state)

        repository.list_user_bookings.assert_called_once_with(
            user_id="user-1",
            booking_reference=None,
            limit=5,
        )
        get_order.assert_not_called()
        self.assertIn("Your recent saved flights", result.update["messages"][0].content)

    def test_supervisor_routes_flight_status_requests(self) -> None:
        with (
            patch.object(supervisor, "classify_travel_query", return_value=True),
            patch.object(supervisor, "extract_travel_info", return_value={
                "needs_flight": False,
                "flight_management_action": "status",
                "flight_booking_reference": "ABC123",
            }),
        ):
            command = supervisor.supervisor_node({
                "messages": [HumanMessage(content="Check flight ABC123")],
            })

        self.assertEqual(command.goto, "flight_status")
        self.assertEqual(command.update["flight_management_action"], "status")
        self.assertEqual(command.update["flight_booking_reference"], "ABC123")


if __name__ == "__main__":
    unittest.main()
