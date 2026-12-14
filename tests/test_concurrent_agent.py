from __future__ import annotations

from threading import Barrier
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage, HumanMessage

from agents import concurrent_agent, supervisor
from agents import graph as graph_module
from agents.graph import create_travel_graph


class ConcurrentTravelWorkflowTests(unittest.TestCase):
    def test_graph_compiles(self) -> None:
        self.assertIsNotNone(create_travel_graph())

    def test_meeting_with_hotel_and_origin_requests_both_services(self) -> None:
        request = (
            "I have a meeting at New York on Friday and I'll be back in two weeks, "
            "I need a hotel too, I stay in Ibadan"
        )
        with patch.object(supervisor, "classify_travel_query", return_value=True):
            command = supervisor.supervisor_node({
                "messages": [HumanMessage(content=request)],
                "trip_details": {},
            })

        self.assertEqual(command.goto, "concurrent_search")
        self.assertTrue(command.update["needs_flight"])
        self.assertTrue(command.update["needs_hotel"])
        self.assertEqual(command.update["flight_passengers"], {"adults": 1, "children": 0})
        self.assertEqual(command.update["hotel_guests"], 1)

    def test_search_subagents_run_concurrently_and_present_together(self) -> None:
        barrier = Barrier(2)

        def fake_search(model, tool, prompt, history):
            barrier.wait(timeout=3)
            if tool is concurrent_agent.search_one_adult_flight:
                return ([{
                    "offer_id": "offer-1",
                    "airline": "Example Air",
                    "total_amount": "50",
                    "total_currency": "USD",
                    "slices": [],
                }], "")
            return ([{
                "hotel_name": "Example Hotel",
                "rate_key": "rate-1",
                "total_amount": "80",
                "currency": "USD",
            }], "")

        with patch.object(concurrent_agent, "_run_search_agent", side_effect=fake_search):
            result = concurrent_agent.concurrent_search_node({
                "messages": [HumanMessage(content="Travel from Ibadan to New York Friday, hotel too")],
                "needs_flight": True,
                "needs_hotel": True,
            })

        text = result["messages"][0].content
        self.assertEqual(len(result["flight_results"]), 1)
        self.assertEqual(len(result["hotel_results"]), 1)
        self.assertIn("Flights:", text)
        self.assertIn("Hotels:", text)
        self.assertEqual(result["current_agent"], "selection_parser")

    def test_search_tools_force_single_adult(self) -> None:
        with patch.object(concurrent_agent, "search_flight", return_value=[]) as flight_search:
            concurrent_agent.search_one_adult_flight.invoke({
                "origin_airport": "IBA",
                "destination_airport": "JFK",
                "cabin_class": "economy",
                "departure_date": "2026-11-06",
                "no_of_adult": 4,
                "no_of_children": 2,
            })
        self.assertEqual(flight_search.call_args.kwargs["no_of_adult"], 1)
        self.assertEqual(flight_search.call_args.kwargs["no_of_children"], 0)

        with patch.object(concurrent_agent, "search_hotels", return_value=[]) as hotel_search:
            concurrent_agent.search_one_adult_hotel.invoke({
                "location": "New York",
                "check_in": "2026-11-06",
                "check_out": "2026-11-20",
                "rooms": 3,
                "adults": 6,
                "children": 2,
            })
        self.assertEqual(hotel_search.call_args.kwargs["rooms"], 1)
        self.assertEqual(hotel_search.call_args.kwargs["adults"], 1)
        self.assertEqual(hotel_search.call_args.kwargs["children"], 0)

    def test_hotel_tool_call_runs_without_graph_runtime_config(self) -> None:
        hotel_options = [{"hotel_name": "Test Hotel", "rate_key": "rate-1"}]
        tool_request = AIMessage(
            content="",
            tool_calls=[{
                "name": "search_one_adult_hotel",
                "args": {
                    "location": "New York",
                    "check_in": "2026-11-06",
                    "check_out": "2026-11-15",
                },
                "id": "hotel-search-1",
                "type": "tool_call",
            }],
        )
        model = unittest.mock.Mock()
        model.invoke.side_effect = [tool_request, AIMessage(content="Found one hotel.")]

        with patch.object(concurrent_agent, "search_hotels", return_value=hotel_options):
            options, response = concurrent_agent._run_search_agent(
                model,
                concurrent_agent.search_one_adult_hotel,
                "Find one hotel",
                [HumanMessage(content="Hotel in New York")],
            )

        self.assertEqual(options, hotel_options)
        self.assertEqual(response, "Found one hotel.")

    def test_natural_language_dual_selection_resolves_actual_options(self) -> None:
        flights = [
            {"offer_id": "f1", "total_amount": "100", "total_currency": "USD", "slices": []},
            {"offer_id": "f2", "total_amount": "200", "total_currency": "USD", "slices": []},
        ]
        hotels = [
            {"hotel_name": "A", "rate_key": "h1", "currency": "USD", "total_amount": "50"},
            {"hotel_name": "B", "rate_key": "h2", "currency": "USD", "total_amount": "60"},
            {"hotel_name": "C", "rate_key": "h3", "currency": "USD", "total_amount": "70"},
        ]
        command = concurrent_agent.selection_parser_node({
            "messages": [HumanMessage(content=(
                "For the flight I pick the second option and for the hotel I pick the third option"
            ))],
            "needs_flight": True,
            "needs_hotel": True,
            "flight_results": flights,
            "hotel_results": hotels,
        })

        self.assertEqual(command.goto, "booking_coordinator")
        self.assertEqual(command.update["flight_selected"], flights[1])
        self.assertEqual(command.update["hotel_selected"], hotels[2])

    def test_booking_requires_details_and_explicit_confirmation(self) -> None:
        selected = {
            "messages": [HumanMessage(content="For flight option one and hotel option one")],
            "flight_selected": {"offer_id": "f1", "slices": []},
            "hotel_selected": {"hotel_name": "Hotel", "rate_key": "h1"},
        }
        details_turn = {
            "messages": [HumanMessage(content=(
                "title: Ms, first name: Jane, last name: Doe, DOB: 1990-01-31, "
                "gender: f, email: jane@example.com, phone: +15551234567"
            ))],
            "flight_selected": selected["flight_selected"],
            "hotel_selected": selected["hotel_selected"],
        }

        ask_details = concurrent_agent.booking_coordinator_node(selected)
        self.assertIn("Please provide", ask_details.update["messages"][0].content)

        ask_confirmation = concurrent_agent.booking_coordinator_node(details_turn)
        self.assertIn("CONFIRM BOOKING", ask_confirmation.update["messages"][0].content)

        confirmation_turn = {
            **details_turn,
            "messages": [HumanMessage(content="CONFIRM BOOKING")],
            "booking_details": ask_confirmation.update["booking_details"],
        }
        with patch.object(concurrent_agent, "_book_confirmed", return_value=({"flight_order": {"id": "order-1"}}, {})) as book:
            completed = concurrent_agent.booking_coordinator_node(confirmation_turn)

        book.assert_called_once()
        self.assertTrue(completed.update["booking_confirmed"])
        self.assertTrue(completed.update["booking_complete"])

    def test_checkpointed_multi_turn_selection_and_confirmation(self) -> None:
        flights = [{
            "offer_id": "flight-1",
            "total_amount": "100",
            "total_currency": "USD",
            "passengers": [{"id": "passenger-1", "type": "adult"}],
            "slices": [],
        }]
        hotels = [{
            "hotel_name": "Test Hotel",
            "rate_key": "hotel-rate-1",
            "currency": "USD",
            "total_amount": "80",
        }]

        def fake_search(state):
            return {
                "messages": [HumanMessage(content="Options found")],
                "flight_results": flights,
                "hotel_results": hotels,
                "current_agent": "selection_parser",
            }

        with (
            patch.object(graph_module, "concurrent_search_node", side_effect=fake_search),
            patch.object(supervisor, "classify_travel_query", return_value=True),
        ):
            graph = create_travel_graph()
            config = {"configurable": {"thread_id": "concurrent-flow-test"}}
            first = graph.invoke({
                "messages": [HumanMessage(content=(
                    "Meeting in New York Friday, hotel too, I stay in Ibadan"
                ))],
            }, config=config)
            self.assertEqual(first["current_agent"], "selection_parser")

            selection = graph.invoke({
                "messages": [HumanMessage(content=(
                    "For the flight I pick the first option and for the hotel I pick the first option"
                ))],
            }, config=config)
            self.assertEqual(selection["flight_selected"], flights[0])
            self.assertEqual(selection["hotel_selected"], hotels[0])
            self.assertEqual(selection["current_agent"], "booking_coordinator")

            details = graph.invoke({
                "messages": [HumanMessage(content=(
                    "title: Ms, first name: Jane, last name: Doe, DOB: 1990-01-31, "
                    "gender: f, email: jane@example.com, phone: +15551234567"
                ))],
            }, config=config)
            self.assertIn("CONFIRM BOOKING", details["messages"][-1].content)

            with patch.object(concurrent_agent, "_book_confirmed", return_value=({"flight_order": {"id": "order-1"}}, {})) as book:
                confirmation = graph.invoke({
                    "messages": [HumanMessage(content="CONFIRM BOOKING")],
                }, config=config)

        book.assert_called_once()
        self.assertTrue(confirmation["booking_complete"])


if __name__ == "__main__":
    unittest.main()
