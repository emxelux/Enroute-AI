"""
Supervisor Agent - Entry point for all user queries.
Classifies intent and routes to appropriate sub-agents.
"""
import re
from typing import Literal
from uuid import uuid4
from langchain_core.messages import SystemMessage, HumanMessage, AIMessage
from langgraph.types import Command
from tools.date_tool import get_today_date
from state import TravelState
from llm.flight_llm import flight_llm
from llm.hotel_llm import hotel_llm
from tools.tavily_tool import tavily_search
from langchain.agents import create_agent
from llm.provider import create_chat_model
from typing_extensions import TypedDict, Annotated, NotRequired
from llm.extractor_llm import extract_llm

# Initialize the supervisor LLM
from langchain.agents.structured_output import ToolStrategy
class ClassifyQuery(TypedDict):
    is_travel: Annotated[bool, ..., "Is the query a travel related topic or not"]

class NeedHotel(TypedDict):
    MISSING: Annotated[bool, ..., "Indicates if the information is missing"]
    needs_accomodation: Annotated[bool, ..., "Indicates if the user needs hotel accommodation"]

class FlightPassengerDetails(TypedDict, total=False):
    title: str
    born_on: str
    gender: str


class ExtractInfo(TypedDict):
    needs_flight: Annotated[bool, ..., "Check whether user needs flight"]
    needs_hotel: NeedHotel
    flight_origin: Annotated[str, ..., "Airport IATA code for the flight origin"]
    flight_destination: Annotated[str, ..., "Airport IATA code for the flight destination"]
    flight_departure_date: Annotated[str, ..., "The departure date of the flight in 'YYYY-MM-DD' format"]
    flight_return_date: Annotated[str | None, ..., "The return date of the flight in 'YYYY-MM-DD' format, or null for a one-way trip"]
    flight_cabln_class: Annotated[str, ..., "One of [economy, first, business] for the cabin class"]
    flight_adults: Annotated[int, ..., "Number of adults for the flight"]
    flight_children: Annotated[int, ..., "Number of children for the flight"]
    flight_infants: Annotated[int, ..., "Number of infants for the flight"]
    flight_passenger_details: NotRequired[FlightPassengerDetails]
    flight_booking_reference: NotRequired[Annotated[str, ..., "Flight booking reference if managing existing booking"]]
    flight_management_action: NotRequired[
        Annotated[
            Literal["status", "history"] | None,
            ...,
            "Flight status/history action",
        ]
    ]
    hotel_location: Annotated[str, ..., "The location (city) of the hotel in the destination location"]
    hotel_check_in: Annotated[str, ..., "The check in date for hotel booking in YYYY-MM-DD format"]
    hotel_check_out: Annotated[str, ..., "The check out date for hotel booking in YYYY-MM-DD format"]
    hotel_adults: Annotated[int, ..., "Number of adults for the hotel"]
    hotel_children_ages: NotRequired[Annotated[list, ..., "Ages of children for the hotel"]]
    hotel_management_action: NotRequired[Annotated[str, ..., "Hotel management action: detail, cancel, change, or null"]]
    hotel_booking_reference: NotRequired[Annotated[str, ..., "Hotel booking reference if managing existing booking"]]
    hotel_change_hotel_code: NotRequired[Annotated[str, ..., "Hotel code for change request"]]
    hotel_change_room_code: NotRequired[Annotated[str, ..., "Room code for change request"]]
    hotel_change_rate_key: NotRequired[Annotated[str, ..., "Rate key for change request"]]
    missing_information: NotRequired[Annotated[str, ..., "Information that could not be determined from the user input messages."]]



c_llm = create_chat_model("classifier", "openai/gpt-oss-20b")
supervisor_llm = create_chat_model("supervisor", "openai/gpt-oss-120b")
classifier_llm = c_llm.with_structured_output(
    ClassifyQuery,
    method="json_mode",
)

with open("prompts/travel_classifier.md", "r") as f:
    TRAVEL_CLASSIFIER_PROMPT = f.read()

with open("prompts/supervisor_prompt.md") as f:
    SUPERVISOR_PROMPT = f.read()

with open("prompts/extraction_prompt.md") as f:
    EXTRACTION_PROMPT = f.read()


def _extracted_value(value, default=None):
    if value is None:
        return default
    if isinstance(value, str):
        value = value.strip()
        if value.casefold() in {"", "missing", "null", "none"}:
            return default
    return value


def classify_travel_query(message: list) -> bool:
    """Classify if query is travel-related."""
    messages = message + [
        SystemMessage(content=TRAVEL_CLASSIFIER_PROMPT),
    ]
    response = classifier_llm.invoke(messages)
    return response["is_travel"]

def extract_travel_info(
    msg: list,
    user_profile: dict[str, str] | None = None,
) -> dict:
    profile_context = []
    if user_profile:
        location = ", ".join(
            value
            for value in (
                user_profile.get("city"),
                user_profile.get("state_province"),
                user_profile.get("country"),
            )
            if value
        )
        if location:
            profile_context.append(SystemMessage(content=(
                "Authenticated user's home location for a default flight origin only: "
                f"{location}. Use this as the origin only when no origin is stated in "
                "the conversation. Never use it to replace an explicit origin or as a "
                "flight destination."
            )))

    extractor = create_agent(
        model = extract_llm,
        response_format=ExtractInfo,
        tools = [tavily_search, get_today_date]
    )
    message = [SystemMessage(content=EXTRACTION_PROMPT)] + profile_context + msg
    messages = {
        "messages": message,
    }
    result = extractor.invoke(messages)
    return result.get("structured_response", {})

# print(extract_travel_info("I want to fly from New York to Paris on 2024-07-15 and return on 2024-07-25. I need a hotel in Paris from 2024-07-15 to 2024-07-25."))

def supervisor_node(state: TravelState):
    """
    Supervisor node - routes to appropriate agent based on trip state.
    """
    if state.get("flight_search_complete"):
        return Command(goto="__end__")

    print("==========STARTING SUPERVISOR NODE===========")
    # Get the last user message
    messages = state.get("messages", [])
    last_user_msg = None
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            last_user_msg = msg.content
            break

    if not last_user_msg:
        return Command(goto="__end__", update={"messages": [AIMessage(content="How can I help you with your travel plans?")]})
    is_travel = classify_travel_query(messages)
    if not is_travel:
        return Command(goto="__end__", update={"messages": [AIMessage(content="I'm sorry, I can only assist with travel-related queries.")]})

    travel_info = extract_travel_info(
        state.get("messages", []),
        state.get("user_profile"),
    )
    print(f"=========================================== \n  {travel_info} \n ==================================")
    flight_management_action = _extracted_value(
        travel_info.get("flight_management_action")
    )
    flight_booking_reference = _extracted_value(
        travel_info.get("flight_booking_reference")
    )
    if (
        flight_management_action in {"status", "history"}
        or flight_booking_reference
    ):
        return Command(
            goto="flight_status",
            update={
                "flight_management_action": (
                    flight_management_action or "status"
                ),
                "flight_booking_reference": flight_booking_reference,
            },
        )
    if travel_info.get("needs_flight"):
        return Command(
            goto="flight_agent",
            update={
                "flight_tracking_id": (
                    state.get("flight_tracking_id") or str(uuid4())
                ),
                "extracted_travel_info": travel_info,
                "booking_details": travel_info.get("flight_passenger_details"),
                "needs_flight": travel_info.get("needs_flight"),
                "flight_origin": _extracted_value(travel_info.get("flight_origin")),
                "flight_destination": _extracted_value(travel_info.get("flight_destination")),
                "flight_departure_date": _extracted_value(
                    travel_info.get("flight_departure_date")
                ),
                "flight_return_date": _extracted_value(
                    travel_info.get("flight_return_date")
                ),
                "flight_cabin_class": _extracted_value(
                    travel_info.get("flight_cabln_class"), "economy"
                ),
                "flight_adults": _extracted_value(
                    travel_info.get("flight_adults"), 1
                ),
                "flight_children": _extracted_value(
                    travel_info.get("flight_children"), 0
                ),
                "flight_infants": _extracted_value(
                    travel_info.get("flight_infants"), 0
                ),
                "flight_search_complete": False,
            },
        )
    return Command(
        goto="__end__",
        update={
            "messages": [
                AIMessage(content="I couldn't identify a flight search request.")
            ]
        },
    )