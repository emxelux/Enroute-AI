import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException
from psycopg import OperationalError
from psycopg_pool import ConnectionPool as PsycopgConnectionPool

from agents.graph import (
    CheckpointUnavailableError,
    run_travel_agent,
)
from main import create_app, travel_chat


class CheckpointReadRecoveryTests(unittest.TestCase):
    def test_retries_only_checkpoint_read_before_invoking_graph(self) -> None:
        graph = Mock()
        snapshot = SimpleNamespace(tasks=[])
        graph.get_state.side_effect = [
            OperationalError("connection closed"),
            snapshot,
        ]
        graph.invoke.return_value = {"messages": []}

        with (
            patch("agents.graph.time.sleep") as sleep,
            self.assertLogs("agents.graph", level="WARNING"),
        ):
            result = run_travel_agent("Hello", graph=graph)

        self.assertEqual(result, {"messages": []})
        self.assertEqual(graph.get_state.call_count, 2)
        graph.invoke.assert_called_once()
        sleep.assert_called_once_with(0.5)

    def test_does_not_invoke_graph_when_checkpoint_retry_is_exhausted(self) -> None:
        graph = Mock()
        graph.get_state.side_effect = OperationalError("connection timed out")

        with (
            patch("agents.graph.time.sleep"),
            self.assertLogs("agents.graph", level="WARNING"),
            self.assertRaises(CheckpointUnavailableError),
        ):
            run_travel_agent("Hello", graph=graph)

        self.assertEqual(graph.get_state.call_count, 2)
        graph.invoke.assert_not_called()

    def test_does_not_retry_non_connection_errors(self) -> None:
        graph = Mock()
        graph.get_state.side_effect = ValueError("invalid graph state")

        with (
            patch("agents.graph.time.sleep") as sleep,
            self.assertRaisesRegex(ValueError, "invalid graph state"),
        ):
            run_travel_agent("Hello", graph=graph)

        graph.get_state.assert_called_once()
        sleep.assert_not_called()

    def test_unavailable_checkpoint_becomes_service_unavailable(self) -> None:
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(travel_graph=object()),
            ),
        )
        user = SimpleNamespace(
            id=uuid4(),
            given_name="Avery",
            family_name="Example",
            email="avery@example.com",
            phone="+14155550123",
            city="San Francisco",
            state_province="California",
            country="US",
        )
        payload = SimpleNamespace(message="Hello", conversation_id=uuid4())

        with (
            patch(
                "main.run_travel_agent",
                side_effect=CheckpointUnavailableError(),
            ),
            self.assertRaises(HTTPException) as raised,
        ):
            travel_chat(payload, request, user)

        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("temporarily unavailable", raised.exception.detail)

    def test_checkpointer_pool_retires_idle_connections_and_checks_checkout(self) -> None:
        app = create_app()
        pool = Mock()
        with (
            patch("main.ConnectionPool", return_value=pool) as pool_factory,
            patch("main.PostgresSaver") as saver_factory,
            patch("main.create_travel_graph"),
        ):
            pool_factory.check_connection = PsycopgConnectionPool.check_connection

            async def run_lifespan() -> None:
                async with app.router.lifespan_context(app):
                    pass

            asyncio.run(run_lifespan())

        pool_args = pool_factory.call_args.kwargs
        self.assertEqual(pool_args["min_size"], 0)
        self.assertEqual(pool_args["max_idle"], 240)
        self.assertIs(
            pool_args["check"],
            PsycopgConnectionPool.check_connection,
        )
        pool.open.assert_called_once_with(wait=True)
        saver_factory.return_value.setup.assert_called_once()
        pool.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
