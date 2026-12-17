from typing import List, Optional, Dict, Any
from typing_extensions import TypedDict
from langgraph.graph import MessagesState


class TravelState(MessagesState):
    """
    State for the Travel Agent workflow.
    Inherits from MessagesState to get message handling.
    """
    # User context
    user_id: Optional[str] = None
    user_country: Optional[str] = None  # For currency conversion
    user_profile: Optional[Dict[str, str]] = None

    # Flight specific
    flight_origin: Optional[str] = None
    flight_destination: Optional[str] = None
    flight_departure_date: Optional[str] = None
    flight_return_date: Optional[str] = None
    flight_cabin_class: Optional[str] = None
    flight_adults: int = 1
    flight_children: int = 0
    flight_infants: int = 0
    flight_search_complete: bool = False
    extracted_travel_info: Optional[Dict[str, Any]] = None
    flight_order: Optional[Dict[str, Any]] = None
    flight_hold_created: bool = False
    flight_tracking_id: Optional[str] = None
    flight_booking_id: Optional[str] = None
    flight_management_action: Optional[str] = None
    flight_booking_reference: Optional[str] = None
    flight_passengers: Optional[Dict[str, int]] = 1  # {"adults": 2, "children": 1}
    flight_results: Optional[List[Dict]] = None
    flight_selected: Optional[Dict] = None

    # Hotel specific
    hotel_location: Optional[str] = None
    hotel_check_in: Optional[str] = None
    hotel_check_out: Optional[str] = None
    hotel_guests: Optional[int] = None
    hotel_results: Optional[List[Dict]] = None
    hotel_selected: Optional[Dict] = None

    # One adult traveler; booking data is only used after explicit confirmation.
    booking_details: Optional[Dict[str, Any]] = None
    booking_confirmed: bool = False
    booking_complete: bool = False
    search_errors: Optional[Dict[str, str]] = None

    # Workflow control
    current_agent: Optional[str] = None  # "supervisor", "flight", "hotel", "payment"
    needs_flight: bool = False
    needs_hotel: bool = False
    ready_for_payment: bool = False
    trip_complete: bool = False

    # Error handling
    error: Optional[str] = None