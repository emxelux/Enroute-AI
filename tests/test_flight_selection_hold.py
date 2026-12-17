from datetime import date, timedelta
import unittest
from unittest.mock import Mock, patch

from sqlalchemy.exc import SQLAlchemyError

from agents import flight_agent, graph as graph_module, supervisor


class PassengerDetailsExtractionTests(unittest.TestCase):
    def test_extracts_title_from_first_person_honorific(self) -> None:
        answer = (
            "Hi, I'm Mr Emmanuel, born on 1st January, 2001 "
            "and I'm a male."
        )
        with patch.object(
            flight_agent.passenger_details_extractor,
            "invoke",
            return_value={"structured_response": {}},
        ):
            details = flight_agent.extract_passenger_details(
                answer,
                requested_fields=["title", "born_on", "gender"],
            )

        self.assertEqual(
            details,
            {
                "title": "mr",
                "born_on": "2001-01-01",
                "gender": "m",
            },
        )

    def test_extracts_natural_date_and_gender_when_agent_omits_fields(self) -> None:
        answer = (
            "Hi I'm Emmanuel by name, born on 1st January, 2001 "
            "and I'm a male."
        )
        with patch.object(
            flight_agent.passenger_details_extractor,
            "invoke",
            return_value={"structured_response": {}},
        ):
            details = flight_agent.extract_passenger_details(
                answer,
                requested_fields=["title", "born_on", "gender"],
            )

        self.assertEqual(
            details,
            {"born_on": "2001-01-01", "gender": "m"},
        )

    def test_discards_gender_without_explicit_evidence(self) -> None:
        with patch.object(
            flight_agent.passenger_details_extractor,
            "invoke",
            return_value={
                "structured_response": {
                    "born_on": "2002-12-13",
                    "gender": "m",
                },
            },
        ) as invoke:
            details = flight_agent.extract_passenger_details(
                "My name is Avery Example and I was born on December 13, 2002.",
                requested_fields=["title", "born_on", "gender"],
            )

        self.assertEqual(details, {"born_on": "2002-12-13"})
        input_messages = invoke.call_args.args[0]["messages"]
        self.assertEqual(len(input_messages), 2)
        self.assertIn("Do not infer gender", input_messages[0].content)
        self.assertIn("Avery Example", input_messages[1].content)

    def test_accepts_gender_with_matching_explicit_evidence(self) -> None:
        with patch.object(
            flight_agent.passenger_details_extractor,
            "invoke",
            return_value={
                "structured_response": {
                    "born_on": "2002-12-13",
                    "gender": "m",
                    "gender_evidence": "I'm male",
                },
            },
        ):
            details = flight_agent.extract_passenger_details(
                "I was born on December 13, 2002 and I'm male.",
                requested_fields=["title", "born_on", "gender"],
            )

        self.assertEqual(details, {"born_on": "2002-12-13", "gender": "m"})

    def test_rejects_gender_evidence_about_another_person(self) -> None:
        with patch.object(
            flight_agent.passenger_details_extractor,
            "invoke",
            return_value={
                "structured_response": {
                    "born_on": "2002-12-13",
                    "gender": "m",
                    "gender_evidence": "My brother is male",
                },
            },
        ):
            details = flight_agent.extract_passenger_details(
                "My brother is male; I was born on December 13, 2002.",
                requested_fields=["title", "born_on", "gender"],
            )

        self.assertNotIn("gender", details)

    def test_invalid_future_birth_date_gets_a_natural_follow_up(self) -> None:
        future_birth_date = (date.today() + timedelta(days=1)).isoformat()
        details = {
            "title": "mr",
            "born_on": future_birth_date,
            "gender": "m",
        }

        self.assertEqual(
            flight_agent._invalid_passenger_detail_fields(details),
            ["born_on"],
        )
        question = flight_agent._passenger_details_question(["born_on"])
        self.assertIn("give your date of birth naturally", question)
        self.assertNotIn("YYYY-MM-DD", question)

    def test_keeps_legacy_labeled_answer_compatibility(self) -> None:
        with patch.object(
            flight_agent.passenger_details_extractor,
            "invoke",
        ) as invoke:
            details = flight_agent.extract_passenger_details(
                "title: ms; born_on: 1988-04-12; gender: f"
            )

        invoke.assert_not_called()
        self.assertEqual(
            details,
            {"title": "ms", "born_on": "1988-04-12", "gender": "f"},
        )


class FlightSelectionHoldTests(unittest.TestCase):
    def setUp(self) -> None:
        self.graph = graph_module.create_travel_graph()
        self.tracking_repository = Mock()
        self.tracking_repository.create_selected_booking.return_value = "booking-123"
        self.tracking_repository.begin_hold.return_value = {"status": "hold_pending"}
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

    def test_display_options_hide_internal_and_passenger_fields(self) -> None:
        options = flight_agent._display_flight_options([{
            "offer_id": "offer-123",
            "_departure_timezone": "America/Los_Angeles",
            "is_changeable": True,
            "passengers": [{"id": "passenger-1"}],
        }])

        self.assertEqual(options, [{
            "offer_id": "offer-123",
            "is_changeable": True,
        }])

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
            patch.object(
                flight_agent,
                "get_flight_tracking_repository",
                return_value=self.tracking_repository,
            ),
            patch.object(
                flight_agent,
                "extract_passenger_details",
                side_effect=[
                    {"born_on": "2002-12-13", "gender": "m"},
                    {"title": "ms"},
                ],
            ) as extract_details,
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
            initial_details_prompt = details_prompt["__interrupt__"][0].value
            self.assertIn("in your own words", initial_details_prompt["question"])
            self.assertNotIn("Use labeled fields", initial_details_prompt["question"])

            title_prompt = self._send(
                "My name is Casey Different, I was born on December 13th, 2002, and I'm male."
            )
            title_interrupt = title_prompt["__interrupt__"][0].value
            self.assertEqual(title_interrupt["missing_fields"], ["title"])
            self.assertIn("What title", title_interrupt["question"])

            held = self._send("Please use Ms.")

        self.assertEqual(
            extract_details.call_args_list[0].args[0],
            "My name is Casey Different, I was born on December 13th, 2002, and I'm male.",
        )
        self.assertEqual(extract_details.call_args_list[1].args[0], "Please use Ms.")
        book.assert_called_once_with(
            offer_id="offer-123",
            passengers=[{
                "id": "passenger-1",
                "title": "ms",
                "given_name": "Avery",
                "family_name": "Example",
                "born_on": "2002-12-13",
                "gender": "m",
                "email": "avery@example.com",
                "phone_number": "+14155550123",
            }],
            hold=True,
            metadata={"flight_tracking_id": searched["flight_tracking_id"]},
        )
        self.assertTrue(held["flight_hold_created"])
        self.assertFalse(held["booking_complete"])
        self.assertEqual(held["flight_order"]["id"], "order-123")
        self.assertNotIn("passengers", held["flight_order"])
        self.assertIsNone(held["user_profile"])
        self.tracking_repository.create_selected_booking.assert_called_once_with(
            user_id="user-1",
            tracking_id=searched["flight_tracking_id"],
            offer=self.offers[0],
        )
        self.tracking_repository.begin_hold.assert_called_once_with(
            user_id="user-1",
            tracking_id=searched["flight_tracking_id"],
        )
        self.tracking_repository.mark_hold_created.assert_called_once()

    def test_missing_gender_is_requested_without_inference_from_name(self) -> None:
        order = {"id": "order-456", "type": "hold"}
        with (
            patch.object(supervisor, "classify_travel_query", return_value=True),
            patch.object(supervisor, "extract_travel_info", return_value=self.flight_info),
            patch.object(flight_agent, "search_flight", return_value=self.offers),
            patch.object(
                flight_agent,
                "get_flight_tracking_repository",
                return_value=self.tracking_repository,
            ),
            patch.object(
                flight_agent,
                "extract_passenger_details",
                side_effect=[
                    {"born_on": "2002-12-13"},
                    {"title": "mr", "gender": "m"},
                ],
            ),
            patch.object(flight_agent, "book_flight", return_value=order) as book,
        ):
            self._send("Fly from San Francisco to New York on January 15")
            self._send("offer-123")
            prompt = self._send(
                "My name is Avery Example and I was born on December 13, 2002."
            )

            interrupt_value = prompt["__interrupt__"][0].value
            self.assertIn("gender", interrupt_value["missing_fields"])
            self.assertIn("won't infer it from your name", interrupt_value["question"])
            held = self._send("I'm male and please use Mr.")

        book.assert_called_once()
        self.assertEqual(
            book.call_args.kwargs["passengers"][0]["gender"],
            "m",
        )
        self.assertTrue(held["flight_hold_created"])

    def test_screenshot_natural_answer_only_reasks_for_title(self) -> None:
        answer = (
            "Hi I'm Emmanuel by name, born on 1st January, 2001 "
            "and I'm a male."
        )
        order = {"id": "order-789", "type": "hold"}
        with (
            patch.object(supervisor, "classify_travel_query", return_value=True),
            patch.object(supervisor, "extract_travel_info", return_value=self.flight_info),
            patch.object(flight_agent, "search_flight", return_value=self.offers),
            patch.object(
                flight_agent,
                "get_flight_tracking_repository",
                return_value=self.tracking_repository,
            ),
            patch.object(
                flight_agent.passenger_details_extractor,
                "invoke",
                return_value={"structured_response": {}},
            ),
            patch.object(flight_agent, "book_flight", return_value=order) as book,
        ):
            self._send("Fly from San Francisco to New York on January 15")
            self._send("offer-123")
            result = self._send(answer)
            held = self._send("Mr")

        interrupt_value = result["__interrupt__"][0].value
        self.assertEqual(interrupt_value["missing_fields"], ["title"])
        self.assertIn("What title", interrupt_value["question"])
        book.assert_called_once()
        self.assertEqual(
            book.call_args.kwargs["passengers"][0],
            {
                "id": "passenger-1",
                "title": "mr",
                "given_name": "Avery",
                "family_name": "Example",
                "born_on": "2001-01-01",
                "gender": "m",
                "email": "avery@example.com",
                "phone_number": "+14155550123",
            },
        )
        self.assertTrue(held["flight_hold_created"])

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

    def test_database_failure_prevents_provider_hold(self) -> None:
        self.tracking_repository.begin_hold.side_effect = SQLAlchemyError(
            "database unavailable"
        )
        state = {
            "flight_selected": self.offers[0],
            "flight_tracking_id": "tracking-1",
            "flight_booking_id": "booking-1",
            "user_id": "user-1",
            "user_profile": self.profile,
            "booking_details": {
                "title": "ms",
                "born_on": "2002-12-13",
                "gender": "f",
            },
        }

        with (
            patch.object(
                flight_agent,
                "get_flight_tracking_repository",
                return_value=self.tracking_repository,
            ),
            patch.object(flight_agent, "book_flight") as book,
        ):
            result = flight_agent.flight_hold_node(state)

        book.assert_not_called()
        self.assertIn("did not place a hold", result.update["messages"][0].content)


if __name__ == "__main__":
    unittest.main()
