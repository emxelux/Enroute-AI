import unittest
from unittest.mock import patch

from tools import flight_tool


def _offer(offer_id: str, amount: str, origin: str = "SFO") -> dict:
    return {
        "id": offer_id,
        "expires_at": "2027-01-14T12:00:00Z",
        "total_amount": amount,
        "total_currency": "USD",
        "slices": [{
            "id": f"slice-{offer_id}",
            "origin": {
                "iata_code": origin,
                "name": "Origin",
                "time_zone": "America/Los_Angeles",
            },
            "destination": {
                "iata_code": "JFK",
                "name": "Destination",
                "time_zone": "America/New_York",
            },
            "segments": [{
                "operating_carrier": {"name": "Example Air"},
                "departing_at": "2027-01-15T08:00:00Z",
                "arriving_at": "2027-01-15T16:00:00Z",
                "marketing_carrier_flight_number": "100",
            }],
        }],
        "conditions": {"change_before_departure": {"allowed": True}},
    }


class FlightToolTests(unittest.TestCase):
    def test_requests_more_supplier_time_and_returns_five_cheapest_matching_offers(self) -> None:
        offers = [_offer(f"offer-{price}", str(price)) for price in range(6)]
        offers.append(_offer("other-route", "1", origin="LAX"))
        offer_request = {
            "passengers": [{"id": "passenger-1", "type": "adult"}],
            "offers": offers,
        }

        with patch.object(flight_tool, "Duffel") as duffel:
            duffel.return_value.create_offer_request.return_value = offer_request
            results = flight_tool.search_flight(
                origin_airport="SFO",
                destination_airport="JFK",
                cabin_class="economy",
                departure_date="2027-01-15",
                return_date="2027-01-20",
            )

        duffel.return_value.create_offer_request.assert_called_once_with(
            slices=[
                {
                    "origin": "SFO",
                    "destination": "JFK",
                    "departure_date": "2027-01-15",
                },
                {
                    "origin": "JFK",
                    "destination": "SFO",
                    "departure_date": "2027-01-20",
                },
            ],
            cabin_class="economy",
            passengers=[{"type": "adult"}],
            supplier_timeout=flight_tool.SUPPLIER_TIMEOUT_MS,
        )
        self.assertEqual(
            [offer["offer_id"] for offer in results],
            ["offer-0", "offer-1", "offer-2", "offer-3", "offer-4"],
        )
        self.assertTrue(results[0]["is_changeable"])
        self.assertEqual(
            results[0]["slices"][0]["_departure_timezone"],
            "America/Los_Angeles",
        )

    def test_returns_available_matching_offers_when_fewer_than_five_exist(self) -> None:
        offer_request = {
            "passengers": [{"id": "passenger-1", "type": "adult"}],
            "offers": [_offer("offer-2", "200"), _offer("offer-1", "100")],
        }

        with patch.object(flight_tool, "Duffel") as duffel:
            duffel.return_value.create_offer_request.return_value = offer_request
            results = flight_tool.search_flight(
                origin_airport="SFO",
                destination_airport="JFK",
                cabin_class="economy",
                departure_date="2027-01-15",
            )

        self.assertEqual([offer["offer_id"] for offer in results], ["offer-1", "offer-2"])

    def test_book_flight_attaches_tracking_metadata(self) -> None:
        passengers = [{"id": "passenger-1"}]
        metadata = {"flight_tracking_id": "tracking-1"}
        with patch.object(flight_tool, "Duffel") as duffel:
            duffel.return_value.create_order.return_value = {"id": "order-1"}

            order = flight_tool.book_flight(
                offer_id="off_1",
                passengers=passengers,
                hold=True,
                metadata=metadata,
            )

        self.assertEqual(order, {"id": "order-1"})
        duffel.return_value.create_order.assert_called_once_with(
            selected_offers=["off_1"],
            passengers=passengers,
            payments=None,
            services=None,
            hold=True,
            metadata=metadata,
        )

    def test_get_flight_order_reads_provider_order(self) -> None:
        with patch.object(flight_tool, "Duffel") as duffel:
            duffel.return_value.get_order.return_value = {"id": "ord_1"}

            order = flight_tool.get_flight_order("ord_1")

        self.assertEqual(order, {"id": "ord_1"})
        duffel.return_value.get_order.assert_called_once_with("ord_1")


if __name__ == "__main__":
    unittest.main()
