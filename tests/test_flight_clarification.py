import unittest
from unittest.mock import Mock, patch

from langchain_core.messages import HumanMessage
from sqlalchemy.exc import SQLAlchemyError

from agents import flight_agent, graph as graph_module, supervisor


def _flight_info(**overrides):
    info = {
        "needs_flight": True,
        "needs_hotel": {"MISSING": False, "needs_accomodation": False},
        "flight_origin": "LAX",
        "flight_destination": "JFK",
        "flight_departure_date": "2027-01-15",
        "flight_return_date": None,
        "flight_cabln_class": "business",
        "flight_adults": 1,
        "flight_children": 0,
        "flight_infants": 0,
        "hotel_location": "MISSING",
    }
    info.update(overrides)
    return info


class FlightClarificationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.graph = graph_module.create_travel_graph()
        self.tracking_repository = Mock()

    def _invoke_initial_request(
        self,
        thread_id: str,
        message: str,
        user_profile: dict[str, str] | None = None,
    ):
        return self.graph.invoke(
            {
                "messages": [HumanMessage(content=message)],
                "user_id": "test-user",
                "user_profile": user_profile,
            },
            config={"configurable": {"thread_id": thread_id}},
        )

    def test_complete_flight_details_search_then_interrupt_for_selection(self) -> None:
        offers = [{"offer_id": "offer-1"}]
        with (
            patch.object(supervisor, "classify_travel_query", return_value=True),
            patch.object(supervisor, "extract_travel_info", return_value=_flight_info(
                flight_return_date="MISSING",
                flight_cabln_class="MISSING",
                flight_adults=None,
                flight_children=None,
            )),
            patch.object(flight_agent, "search_flight", return_value=offers) as search,
            patch.object(
                flight_agent,
                "get_flight_tracking_repository",
                return_value=self.tracking_repository,
            ),
        ):
            result = self._invoke_initial_request(
                "complete-request", "Fly from Los Angeles to New York on January 15"
            )

        search.assert_called_once_with(
            origin_airport="LAX",
            destination_airport="JFK",
            cabin_class="economy",
            departure_date="2027-01-15",
            return_date=None,
            no_of_adult=1,
            no_of_children=0,
        )
        self.assertTrue(result["flight_search_complete"])
        self.assertEqual(result["flight_results"], offers)
        self.assertEqual(result["extracted_travel_info"]["flight_infants"], 0)
        self.assertEqual(
            result["__interrupt__"][0].value["type"],
            "flight_offer_selection",
        )
        self.assertEqual(
            [
                call.kwargs["event_type"]
                for call in self.tracking_repository.record_event.call_args_list
            ],
            ["search_started", "search_completed"],
        )

    def test_empty_search_persists_no_results(self) -> None:
        with (
            patch.object(supervisor, "classify_travel_query", return_value=True),
            patch.object(supervisor, "extract_travel_info", return_value=_flight_info()),
            patch.object(flight_agent, "search_flight", return_value=[]),
            patch.object(
                flight_agent,
                "get_flight_tracking_repository",
                return_value=self.tracking_repository,
            ),
        ):
            result = self._invoke_initial_request(
                "empty-search", "Fly from Los Angeles to New York on January 15"
            )

        self.assertTrue(result["flight_search_complete"])
        self.assertEqual(result["flight_results"], [])
        self.assertEqual(
            [
                call.kwargs["event_type"]
                for call in self.tracking_repository.record_event.call_args_list
            ],
            ["search_started", "search_no_results"],
        )

    def test_search_continues_when_search_event_cannot_be_saved(self) -> None:
        self.tracking_repository.record_event.side_effect = [
            SQLAlchemyError("database unavailable"),
            None,
        ]
        offers = [{"offer_id": "offer-1"}]
        with (
            patch.object(supervisor, "classify_travel_query", return_value=True),
            patch.object(supervisor, "extract_travel_info", return_value=_flight_info()),
            patch.object(flight_agent, "search_flight", return_value=offers) as search,
            patch.object(
                flight_agent,
                "get_flight_tracking_repository",
                return_value=self.tracking_repository,
            ),
        ):
            result = self._invoke_initial_request(
                "tracking-write-failure",
                "Fly from Los Angeles to New York on January 15",
            )

        search.assert_called_once()
        self.assertEqual(
            result["__interrupt__"][0].value["type"],
            "flight_offer_selection",
        )
        self.assertIn(
            "Search analytics could not be saved",
            result["messages"][-1].content,
        )

    def test_missing_required_details_interrupt_together_before_search(self) -> None:
        with (
            patch.object(supervisor, "classify_travel_query", return_value=True),
            patch.object(supervisor, "extract_travel_info", return_value=_flight_info(
                flight_origin="MISSING",
                flight_departure_date="MISSING",
            )),
            patch.object(flight_agent, "search_flight") as search,
        ):
            result = self._invoke_initial_request(
                "missing-details", "I want to fly to New York"
            )

        interrupt_value = result["__interrupt__"][0].value
        self.assertEqual(
            interrupt_value["missing_fields"],
            ["flight_origin", "flight_departure_date"],
        )
        self.assertIn("origin airport or city", interrupt_value["question"])
        self.assertIn("departure date", interrupt_value["question"])
        search.assert_not_called()

    def test_resume_appends_answer_and_reextracts_full_history(self) -> None:
        extracted = [
            _flight_info(flight_origin="MISSING"),
            _flight_info(flight_origin="SFO"),
        ]
        original_request = "I want to fly to New York on January 15"
        with (
            patch.object(supervisor, "classify_travel_query", return_value=True),
            patch.object(supervisor, "extract_travel_info", side_effect=extracted) as extract,
            patch.object(flight_agent, "search_flight", return_value=[{"offer_id": "offer-2"}]) as search,
            patch.object(
                flight_agent,
                "get_flight_tracking_repository",
                return_value=self.tracking_repository,
            ),
            patch.object(graph_module, "travel_graph", self.graph),
        ):
            first = self._invoke_initial_request(
                "resume-details", original_request
            )
            result = graph_module.resume_travel_agent(
                "My origin airport is San Francisco (SFO).",
                thread_id="resume-details",
            )

        self.assertIn("__interrupt__", first)
        history_used_for_reextraction = extract.call_args_list[1].args[0]
        self.assertEqual(history_used_for_reextraction[0].content, original_request)
        self.assertIn("origin airport or city", history_used_for_reextraction[-2].content)
        self.assertEqual(
            history_used_for_reextraction[-1].content,
            "My origin airport is San Francisco (SFO).",
        )
        search.assert_called_once()
        self.assertEqual(search.call_args.kwargs["origin_airport"], "SFO")
        self.assertTrue(result["flight_search_complete"])
        self.assertEqual(
            result["__interrupt__"][0].value["type"],
            "flight_offer_selection",
        )


if __name__ == "__main__":
    unittest.main()
