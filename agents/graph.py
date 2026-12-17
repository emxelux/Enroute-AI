"""Main LangGraph workflow for supervisor-led flight search and clarification."""
import logging
import time

from langgraph.graph import StateGraph, START
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from psycopg import OperationalError
from psycopg_pool import PoolTimeout

from state import TravelState
from agents.supervisor import supervisor_node
from agents.flight_agent import (
    flight_agent_node,
    flight_hold_node,
    flight_selection_node,
    flight_status_node,
)

logger = logging.getLogger(__name__)


class CheckpointUnavailableError(RuntimeError):
    """Raised when the checkpoint store remains unavailable after a safe retry."""


def _read_checkpoint_state(active_graph, config):
    try:
        return active_graph.get_state(config)
    except (OperationalError, PoolTimeout) as exc:
        logger.warning(
            "Checkpoint state read failed; retrying once: %s",
            exc,
            exc_info=True,
        )

    time.sleep(0.5)
    try:
        return active_graph.get_state(config)
    except (OperationalError, PoolTimeout) as exc:
        logger.exception("Checkpoint state read failed after retry")
        raise CheckpointUnavailableError(
            "Could not read conversation state from the checkpoint store."
        ) from exc


def create_travel_graph(checkpointer=None):
    """
    Create the travel agent workflow graph.

    Args:
        checkpointer: LangGraph checkpointer (PostgresSaver for production, MemorySaver for dev)

    Returns:
        Compiled graph
    """
    graph = StateGraph(TravelState)

    graph.add_node("supervisor", supervisor_node)
    graph.add_node("flight_agent", flight_agent_node)
    graph.add_node("flight_selection", flight_selection_node)
    graph.add_node("flight_hold", flight_hold_node)
    graph.add_node("flight_status", flight_status_node)

    graph.add_edge(START, "supervisor")
    # Compile with checkpointer
    if checkpointer is None:
        checkpointer = MemorySaver()

    return graph.compile(checkpointer=checkpointer)


def create_postgres_checkpointer():
    """Create PostgreSQL checkpointer for production."""
    import os
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise ValueError("DATABASE_URL not set")
    return PostgresSaver.from_conn_string(database_url)


# For development/testing
travel_graph = create_travel_graph()


def run_travel_agent(
    user_message: str,
    thread_id: str = "default23",
    user_id: str = "user123",
    user_country: str = "NG",
    user_profile: dict[str, str] | None = None,
    graph=None,
):
    """
    Start a travel request. Resume a clarification with resume_travel_agent.

    Args:
        user_message: User's input
        thread_id: Conversation thread ID
        user_id: User ID from authentication
        user_country: User's country for currency conversion

    Returns:
        Current state, including ``__interrupt__`` when user clarification is needed.
    """
    from langchain_core.messages import HumanMessage

    config = {"configurable": {"thread_id": thread_id}}
    active_graph = graph or travel_graph
    snapshot = _read_checkpoint_state(active_graph, config)
    if any(task.interrupts for task in snapshot.tasks):
        return active_graph.invoke(Command(resume=user_message), config=config)

    initial_state = {
        "messages": [HumanMessage(content=user_message)],
        "user_id": user_id,
        "user_country": user_country,
        "user_profile": user_profile,
        "needs_flight": False,
        "flight_origin": None,
        "flight_destination": None,
        "flight_departure_date": None,
        "flight_return_date": None,
        "flight_cabin_class": None,
        "flight_adults": 1,
        "flight_children": 0,
        "flight_infants": 0,
        "flight_results": None,
        "flight_search_complete": False,
        "extracted_travel_info": None,
        "flight_selected": None,
        "flight_order": None,
        "flight_hold_created": False,
        "flight_tracking_id": None,
        "flight_booking_id": None,
        "flight_management_action": None,
        "flight_booking_reference": None,
        "booking_details": None,
        "booking_confirmed": False,
        "booking_complete": False,
    }

    result = active_graph.invoke(initial_state, config=config)
    return result


def resume_travel_agent(
    user_message: str,
    thread_id: str = "default23",
    graph=None,
):
    """Resume a paused workflow with the clarification for the same thread."""
    if not user_message.strip():
        raise ValueError("A non-empty clarification answer is required.")

    config = {"configurable": {"thread_id": thread_id}}
    return (graph or travel_graph).invoke(Command(resume=user_message), config=config)

