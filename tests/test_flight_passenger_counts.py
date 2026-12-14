import unittest
from unittest.mock import patch

from langchain_core.messages import HumanMessage

from agents import supervisor


class FlightPassengerCountTests(unittest.TestCase):
    def test_supervisor_passes_extracted_passenger_counts(self) -> None:
        with (
            patch.object(supervisor, "classify_travel_query", return_value=True),
            patch.object(supervisor, "extract_travel_info", return_value={
                "needs_flight": True,
                "flight_adults": 2,
                "flight_children": 1,
            }),
        ):
            command = supervisor.supervisor_node({
                "messages": [HumanMessage(content="Fly to New York")],
            })

        self.assertEqual(command.update["flight_adults"], 2)
        self.assertEqual(command.update["flight_children"], 1)

    def test_supervisor_defaults_missing_passenger_counts(self) -> None:
        with (
            patch.object(supervisor, "classify_travel_query", return_value=True),
            patch.object(supervisor, "extract_travel_info", return_value={
                "needs_flight": True,
            }),
        ):
            command = supervisor.supervisor_node({
                "messages": [HumanMessage(content="Fly to New York")],
            })

        self.assertEqual(command.update["flight_adults"], 1)
        self.assertEqual(command.update["flight_children"], 0)


if __name__ == "__main__":
    unittest.main()
