import unittest
from unittest.mock import patch

from agents import flight_agent, graph as graph_module, supervisor


class FlightSelectionHoldTests(unittest.TestCase):
    def setUp(self) -> None:
        self.graph = graph_module.create_travel_graph()
        self.profile = {
            "given_name": "Avery",
            "family_name": "Example",
            "email": "avery@example.com",
            "phone": "+14155550123",
            "city": "San Francisco",
            "state_province": "California",
            "country": "US",
        }
        self.flight_info = {
            "needs_flight": True,
            "needs_hotel": {"MISSING": False, "needs_accomodation": False},
            "flight_origin": "SFO",
            "flight_destination": "JFK",
            "flight_departure_date": "2027-01-15",
            "flight_return_date": None,
            "flight_cabln_class": "economy",
            "flight_adults": 1,
            "flight_children": 0,
            "flight_infants": 0,
        }
        self.offers = [{
            "offer_id": "offer-123",
            "expires_at": "2027-01-14T12:00:00Z",
            "total_amount": "120.00",
            "total_currency": "USD",
            "trip_type": "one-way",
            "slices": [],
            "passengers": [{"id": "passenger-1", "type": "adult"}],
        }]

    def _send(self, message: str):
        return graph_module.run_travel_agent(
            message,
            thread_id="one-adult-flight-hold",
            user_id="user-1",
            user_country="US",
            user_profile=self.profile,
            graph=self.graph,
        )

    def test_select_offer_then_hold_with_user_profile(self) -> None:
        order = {
            "id": "order-123",
            "type": "hold",
            "booking_reference": "ABC123",
            "expires_at": "2027-01-15T12:00:00Z",
            "total_amount": "120.00",
            "total_currency": "USD",
            "passengers": [{"email": "private@example.com"}],
        }
        with (
            patch.object(supervisor, "classify_travel_query", return_value=True),
            patch.object(supervisor, "extract_travel_info", return_value=self.flight_info),
            patch.object(flight_agent, "search_flight", return_value=self.offers),
            patch.object(flight_agent, "book_flight", return_value=order) as book,
        ):
            searched = self._send("Fly from San Francisco to New York on January 15")
            selection_prompt = searched["__interrupt__"][0].value
            self.assertEqual(selection_prompt["type"], "flight_offer_selection")
            self.assertNotIn("passengers", selection_prompt["options"][0])

            invalid_selection = self._send("not-an-offer")
            self.assertEqual(
                invalid_selection["__interrupt__"][0].value["type"],
                "flight_offer_selection",
            )
            book.assert_not_called()

            details_prompt = self._send("offer-123")
            self.assertEqual(
                details_prompt["__interrupt__"][0].value["type"],
                "flight_passenger_details",
            )
            held = self._send(
                "title: ms; born_on: 1988-04-12; gender: f"
            )

        book.assert_called_once_with(
            offer_id="offer-123",
            passengers=[{
                "id": "passenger-1",
                "title": "ms",
                "given_name": "Avery",
                "family_name": "Example",
                "born_on": "1988-04-12",
                "gender": "f",
                "email": "avery@example.com",
                "phone_number": "+14155550123",
            }],
            hold=True,
        )
        self.assertTrue(held["flight_hold_created"])
        self.assertFalse(held["booking_complete"])
        self.assertEqual(held["flight_order"]["id"], "order-123")
        self.assertNotIn("passengers", held["flight_order"])
        self.assertIsNone(held["user_profile"])

    def test_multiple_passengers_are_not_searched_or_held(self) -> None:
        multi_passenger_info = {
            **self.flight_info,
            "flight_adults": 2,
        }
        with (
            patch.object(supervisor, "classify_travel_query", return_value=True),
            patch.object(supervisor, "extract_travel_info", return_value=multi_passenger_info),
            patch.object(flight_agent, "search_flight") as search,
        ):
            result = self._send("We are two adults flying from San Francisco to New York")

        search.assert_not_called()
        self.assertFalse(result.get("flight_hold_created", False))
        self.assertIn("one adult", result["messages"][-1].content)

    def test_infant_is_not_silently_omitted_from_search(self) -> None:
        infant_info = {
            **self.flight_info,
            "flight_infants": 1,
        }
        with (
            patch.object(supervisor, "classify_travel_query", return_value=True),
            patch.object(supervisor, "extract_travel_info", return_value=infant_info),
            patch.object(flight_agent, "search_flight") as search,
        ):
            result = self._send("One adult and one infant flying from SFO to JFK")

        search.assert_not_called()
        self.assertIn("infants", result["messages"][-1].content)


if __name__ == "__main__":
    unittest.main()
