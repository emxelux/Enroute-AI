"""
Flight Sub-Agent - Handles flight search, selection, and booking.
"""
from datetime import date, datetime
import json
import re
from collections.abc import Mapping
from typing_extensions import TypedDict

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.types import Command, interrupt
from llm.extractor_llm import extract_llm
from state import TravelState
from tools.flight_tool import (
    build_passenger_for_booking,
    book_flight,
    search_flight,
)


class PassengerDetailsExtraction(TypedDict, total=False):
    title: str | None
    born_on: str | None
    gender: str | None
    gender_evidence: str | None


PASSENGER_DETAILS_EXTRACTION_PROMPT = """Extract only the flight passenger details explicitly stated in the user's latest reply.

Return:
- title only if the user explicitly requests one of: mr, mrs, ms, miss, mstr
- born_on as an ISO date (YYYY-MM-DD) only when the reply gives an unambiguous date of birth
- gender as m for an explicit male/man statement, f for an explicit female/woman statement, or x for an explicit X/non-binary statement; also return gender_evidence as the exact words the user used to describe their own gender

Do not infer gender or title from a person's name, pronouns, or any other detail. The gender evidence must be explicitly present in the reply and must directly describe the user, not another person. Do not treat a name as a booking name; the authenticated account supplies that separately. Leave any missing, ambiguous, or unsupported value out of the result. Do not invent or guess values."""

passenger_details_extractor = create_agent(
    model=extract_llm,
    response_format=PassengerDetailsExtraction,
)


with open("prompts/flight_agent_prompt.md", "r") as f:
    FLIGHT_AGENT_PROMPT = f.read()


def extract_flight_info_from_state(state: TravelState):
    """
    Extracts flight information from the state object.
    Returns a dictionary with flight details.
    """
    return {
        **(state.get("extracted_travel_info") or {}),
        "flight_origin": state.get("flight_origin"),
        "flight_destination": state.get("flight_destination"),
        "flight_departure_date": state.get("flight_departure_date"),
        "flight_return_date": state.get("flight_return_date"),
        "flight_cabin_class": state.get("flight_cabin_class"),
        "flight_adults": state.get("flight_adults", 1),
        "flight_children": state.get("flight_children", 0),
    }


def _missing_required_flight_fields(state: TravelState) -> list[str]:
    missing = []

    for field in ("flight_origin", "flight_destination"):
        value = state.get(field)
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z]{3}", value.strip()):
            missing.append(field)

    departure_date = state.get("flight_departure_date")
    if not isinstance(departure_date, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}", departure_date.strip()
    ):
        missing.append("flight_departure_date")
    else:
        try:
            date.fromisoformat(departure_date.strip())
        except ValueError:
            missing.append("flight_departure_date")

    return missing


def _display_flight_options(flight_results: list[dict]) -> list[dict]:
    return [
        {key: value for key, value in offer.items() if key != "passengers"}
        for offer in flight_results
    ]


def _find_selected_offer(selection: str, flight_results: list[dict]) -> dict | None:
    selection = selection.strip()
    exact_matches = [
        offer
        for offer in flight_results
        if offer.get("offer_id") == selection
    ]
    if len(exact_matches) == 1:
        return exact_matches[0]

    mentioned_matches = [
        offer
        for offer in flight_results
        if isinstance(offer.get("offer_id"), str)
        and offer["offer_id"] in selection
    ]
    return mentioned_matches[0] if len(mentioned_matches) == 1 else None


def _parse_passenger_details(answer: object) -> dict[str, str]:
    if isinstance(answer, Mapping):
        values = dict(answer)
    elif isinstance(answer, str):
        try:
            decoded = json.loads(answer)
        except json.JSONDecodeError:
            decoded = None
        if isinstance(decoded, dict):
            values = decoded
        else:
            values = {}
            for part in re.split(r"[\n,;]+", answer):
                key, separator, value = part.partition(":")
                if separator:
                    values[key.strip().casefold()] = value.strip()
    else:
        return {}

    title = values.get("title")
    born_on = (
        values.get("born_on")
        or values.get("date_of_birth")
        or values.get("dob")
    )
    gender = values.get("gender")
    parsed = {}
    if isinstance(title, str):
        parsed["title"] = title.strip().casefold()
    if isinstance(born_on, str):
        parsed["born_on"] = born_on.strip()
    if isinstance(gender, str):
        parsed["gender"] = gender.strip().casefold()
    return parsed


def _normalize_extracted_passenger_details(
    values: Mapping[str, object],
) -> dict[str, str]:
    normalized = {}
    title = values.get("title")
    if isinstance(title, str):
        normalized["title"] = title.strip().casefold().rstrip(".")

    born_on = values.get("born_on")
    if isinstance(born_on, str):
        normalized["born_on"] = born_on.strip()

    gender = values.get("gender")
    if isinstance(gender, str):
        gender_value = gender.strip().casefold()
        normalized["gender"] = {
            "male": "m",
            "man": "m",
            "female": "f",
            "woman": "f",
            "non-binary": "x",
            "nonbinary": "x",
        }.get(gender_value, gender_value)
    return normalized


def _explicit_gender_code(evidence: str, allow_bare: bool = False) -> str | None:
    value = evidence.strip().casefold().strip(" .,!?:;\"'")
    direct_values = {
        "m": "m",
        "male": "m",
        "man": "m",
        "f": "f",
        "female": "f",
        "woman": "f",
        "x": "x",
        "non-binary": "x",
        "nonbinary": "x",
    }
    if allow_bare and value in direct_values:
        return direct_values[value]

    match = re.search(
        r"\b(?:i am|i['’]m|my gender is|i identify as)\s+"
        r"(?:a\s+)?(?P<gender>male|man|female|woman|non[\s-]?binary|x)\b",
        value,
    )
    if not match:
        return None
    return direct_values[match.group("gender").replace(" ", "-")]


def _extract_explicit_passenger_details(
    answer: str,
    requested_fields: list[str] | None = None,
) -> dict[str, str]:
    extracted = {}
    title_match = re.search(
        r"\b(?:please use|use|my title is|i prefer|call me|i am|i['’]m|my name is)\s+"
        r"(?:the title\s+)?(?P<title>mstr|mrs|miss|mr|ms)\b",
        answer,
        re.IGNORECASE,
    )
    if title_match:
        extracted["title"] = title_match.group("title").casefold()
    elif "title" in (requested_fields or []):
        bare_title = re.fullmatch(
            r"\s*(?P<title>mstr|mrs|miss|mr|ms)\.?\s*",
            answer,
            re.IGNORECASE,
        )
        if bare_title:
            extracted["title"] = bare_title.group("title").casefold()

    date_pattern = (
        r"(?:\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]+\s*,?\s+\d{4}"
        r"|[A-Za-z]+\s+\d{1,2}(?:st|nd|rd|th)?\s*,?\s+\d{4}"
        r"|\d{4}-\d{2}-\d{2})"
    )
    birth_date = re.search(
        rf"\b(?:born(?:\s+on)?|date of birth(?:\s+is)?|dob(?:\s+is)?)\s+"
        rf"(?P<date>{date_pattern})",
        answer,
        re.IGNORECASE,
    )
    if birth_date:
        value = re.sub(
            r"(?<=\d)(?:st|nd|rd|th)\b",
            "",
            birth_date.group("date"),
            flags=re.IGNORECASE,
        ).replace(",", "")
        for date_format in (
            "%Y-%m-%d",
            "%d %B %Y",
            "%d %b %Y",
            "%B %d %Y",
            "%b %d %Y",
        ):
            try:
                extracted["born_on"] = (
                    datetime.strptime(value.strip(), date_format)
                    .date()
                    .isoformat()
                )
            except ValueError:
                continue
            break

    gender = _explicit_gender_code(
        answer,
        allow_bare="gender" in (requested_fields or []),
    )
    if gender:
        extracted["gender"] = gender
    return extracted


def extract_passenger_details(
    answer: object,
    requested_fields: list[str] | None = None,
) -> dict[str, str]:
    """Extract normalized booking fields from a natural-language HITL answer."""
    parsed = _normalize_extracted_passenger_details(_parse_passenger_details(answer))
    if not isinstance(answer, str) or not answer.strip():
        return parsed
    if not _invalid_passenger_detail_fields(parsed):
        return parsed

    result = passenger_details_extractor.invoke({
        "messages": [
            SystemMessage(content=PASSENGER_DETAILS_EXTRACTION_PROMPT),
            HumanMessage(content=answer.strip()),
        ],
    })
    extracted = result.get("structured_response")
    if not isinstance(extracted, Mapping):
        raise RuntimeError("Passenger detail extraction returned no structured response.")
    normalized = _normalize_extracted_passenger_details(extracted)
    if "gender" in normalized:
        evidence = extracted.get("gender_evidence")
        requested_gender = "gender" in (requested_fields or [])
        if (
            not isinstance(evidence, str)
            or evidence.casefold() not in answer.casefold()
            or _explicit_gender_code(
                evidence,
                allow_bare=requested_gender,
            ) != normalized["gender"]
        ):
            normalized.pop("gender")
    return {
        **normalized,
        **_extract_explicit_passenger_details(answer, requested_fields),
        **parsed,
    }


def _invalid_passenger_detail_fields(details: dict) -> list[str]:
    invalid = []
    title = details.get("title")
    if title not in {"mr", "mrs", "ms", "miss", "mstr"}:
        invalid.append("title")

    born_on = details.get("born_on")
    if isinstance(born_on, str):
        try:
            parsed_date = date.fromisoformat(born_on)
        except ValueError:
            invalid.append("born_on")
        else:
            if parsed_date >= date.today():
                invalid.append("born_on")
    else:
        invalid.append("born_on")

    if details.get("gender") not in {"m", "f", "x"}:
        invalid.append("gender")
    return invalid


def _passenger_details_question(fields: list[str]) -> str:
    labels = {
        "title": "title",
        "born_on": "date of birth",
        "gender": "gender",
    }
    needed = [labels[field] for field in fields]
    if needed == ["title"]:
        return (
            "What title would you like me to use for the booking? "
            "For example, Mr, Mrs, Ms, Miss, or Mstr."
        )
    if needed == ["born_on"]:
        return (
            "What is your date of birth? You can give it naturally, "
            "for example, December 13, 2002."
        )
    if needed == ["gender"]:
        return (
            "How do you describe your gender? Please state it explicitly; "
            "I won't infer it from your name."
        )
    question = (
        "To prepare the flight hold, please share your "
        + ", ".join(needed)
        + " in your own words."
    )
    if "title" in fields:
        question += " For the title, choose Mr, Mrs, Ms, Miss, or Mstr."
    if "born_on" in fields:
        question += (
            " You can give your date of birth naturally, "
            "for example, December 13, 2002."
        )
    if "gender" in fields:
        question += " Please state your gender explicitly; I won't infer it from your name."
    return question


def _order_summary(order: dict) -> dict:
    order_data = order.get("data")
    if isinstance(order_data, dict):
        order = order_data
    order_id = order.get("id")
    if not order_id:
        raise ValueError("Duffel returned a hold order without an order ID.")
    keys = (
        "id",
        "booking_reference",
        "type",
        "status",
        "expires_at",
        "total_amount",
        "total_currency",
    )
    return {key: order[key] for key in keys if key in order}


def flight_agent_node(state: TravelState):
    if not state.get("needs_flight"):
        return Command(goto="__end__")
    missing_fields = _missing_required_flight_fields(state)
    if missing_fields:
        labels = {
            "flight_origin": "origin airport or city",
            "flight_destination": "destination airport or city",
            "flight_departure_date": "departure date",
        }
        question = (
            "Before I can search for flights, please provide "
            + ", ".join(labels[field] for field in missing_fields)
            + "."
        )
        answer = interrupt({
            "type": "flight_search_details",
            "question": question,
            "missing_fields": missing_fields,
        })
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("A non-empty text answer is required to continue flight search.")
        return Command(
            goto="supervisor",
            update={
                "messages": [
                    AIMessage(content=question),
                    HumanMessage(content=answer.strip()),
                ]
            },
        )

    if (
        state.get("flight_adults") != 1
        or state.get("flight_children") != 0
        or state.get("flight_infants", 0) != 0
    ):
        return Command(
            goto="__end__",
            update={"messages": [AIMessage(
                content="Flight holds currently support one adult and no children or infants."
            )]},
        )

    origin = state.get("flight_origin")
    destination = state.get("flight_destination")
    departure_date = state.get("flight_departure_date")
    if not all(isinstance(value, str) for value in (origin, destination, departure_date)):
        raise ValueError("Flight route and departure date were not validated.")

    flight_results = search_flight(
        origin_airport=origin.strip().upper(),
        destination_airport=destination.strip().upper(),
        cabin_class=state.get("flight_cabin_class") or "economy",
        departure_date=departure_date.strip(),
        return_date=state.get("flight_return_date"),
        no_of_adult=state.get("flight_adults", 1),
        no_of_children=state.get("flight_children", 0),
    )
    if not flight_results:
        return Command(
            goto="__end__",
            update={
                "flight_results": [],
                "flight_search_complete": True,
                "messages": [AIMessage(content="No flight options were found for that trip.")],
            },
        )
    return Command(
        goto="flight_selection",
        update={
            "flight_results": flight_results,
            "flight_search_complete": True,
            "messages": [
                AIMessage(content=f"Found {len(flight_results)} flight options.")
            ],
        },
    )


def flight_selection_node(state: TravelState):
    flight_results = state.get("flight_results") or []
    if not flight_results:
        return Command(goto="__end__")

    question = "Reply with the offer ID of the flight you want to hold."
    answer = interrupt({
        "type": "flight_offer_selection",
        "question": question,
        "options": _display_flight_options(flight_results),
    })
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("A non-empty offer ID is required to select a flight.")

    selected_offer = _find_selected_offer(answer, flight_results)
    if selected_offer is None:
        return Command(
            goto="flight_selection",
            update={
                "messages": [
                    AIMessage(content="I couldn't match that to an offer ID. Please choose one of the listed IDs."),
                    HumanMessage(content=answer.strip()),
                ]
            },
        )

    offer_passengers = selected_offer.get("passengers")
    if (
        not isinstance(offer_passengers, list)
        or len(offer_passengers) != 1
        or offer_passengers[0].get("type") != "adult"
        or not offer_passengers[0].get("id")
    ):
        return Command(
            goto="__end__",
            update={"messages": [AIMessage(
                content="This offer does not contain exactly one adult passenger, so I cannot place the hold."
            )]},
        )

    return Command(
        goto="flight_hold",
        update={
            "flight_selected": selected_offer,
            "messages": [
                AIMessage(content="Flight selected. I need a few traveler details before placing the hold."),
                HumanMessage(content=f"Selected offer ID: {selected_offer['offer_id']}"),
            ],
        },
    )


def flight_hold_node(state: TravelState):
    selected_offer = state.get("flight_selected")
    if not selected_offer:
        return Command(
            goto="__end__",
            update={"messages": [AIMessage(content="Select a flight before requesting a hold.") ]},
        )

    profile = state.get("user_profile") or {}
    required_profile_fields = ("given_name", "family_name", "email", "phone")
    if any(not profile.get(field) for field in required_profile_fields):
        return Command(
            goto="__end__",
            update={"messages": [AIMessage(
                content="Your account is missing passenger contact details required for the hold."
            )]},
        )

    details = dict(state.get("booking_details") or {})
    invalid_fields = _invalid_passenger_detail_fields(details)
    if invalid_fields:
        question = _passenger_details_question(invalid_fields)
        answer = interrupt({
            "type": "flight_passenger_details",
            "question": question,
            "missing_fields": invalid_fields,
        })
        details.update(extract_passenger_details(answer, invalid_fields))
        invalid_fields = _invalid_passenger_detail_fields(details)
        if invalid_fields:
            question = _passenger_details_question(invalid_fields)
            return Command(
                goto="flight_hold",
                update={
                    "booking_details": details,
                    "messages": [AIMessage(
                        content=question
                    )],
                },
            )

    offer_passengers = selected_offer.get("passengers")
    if not isinstance(offer_passengers, list) or len(offer_passengers) != 1:
        raise ValueError("The selected flight does not contain exactly one passenger.")

    passenger_details = {
        **details,
        "given_name": profile["given_name"],
        "family_name": profile["family_name"],
        "email": profile["email"],
        "phone_number": profile["phone"],
    }
    passenger = build_passenger_for_booking(
        offer_passengers[0],
        passenger_details,
    )
    order = book_flight(
        offer_id=selected_offer["offer_id"],
        passengers=[passenger],
        hold=True,
    )
    summary = _order_summary(order)
    return Command(
        goto="__end__",
        update={
            "flight_order": summary,
            "flight_hold_created": True,
            "booking_confirmed": True,
            "booking_complete": False,
            "booking_details": None,
            "extracted_travel_info": None,
            "user_profile": None,
            "messages": [AIMessage(
                content=(
                    "The flight has been placed on hold without payment. "
                    f"Duffel order ID: {summary['id']}."
                )
            )],
        },
    )