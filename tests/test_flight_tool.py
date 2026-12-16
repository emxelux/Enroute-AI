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
            "origin": {"iata_code": origin, "name": "Origin"},
            "destination": {"iata_code": "JFK", "name": "Destination"},
            "segments": [{
                "operating_carrier": {"name": "Example Air"},
                "departing_at": "2027-01-15T08:00:00Z",
                "arriving_at": "2027-01-15T16:00:00Z",
                "marketing_carrier_flight_number": "100",
            }],
        }],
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


if __name__ == "__main__":
    unittest.main()
