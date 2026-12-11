"""Mock travel provider exposed over MCP (Model Context Protocol).

Run standalone (stdio):   python -m app.mcp_servers.travel_server
Environment:              MOCK_PROVIDER_DB (sqlite path; default in-memory), MOCK_PROVIDER_TZ (default Asia/Kolkata)

Tools: search_trains, search_flights, search_buses, get_trip_details, book_ticket, get_booking_status.

Conventions:
 - Expected problems (bad input, unknown place, sold out, not confirmed...) come back as structured responses
   `{ok: false, error: {code, message, candidates}}`, so callers can react deterministically.
 - Calls with the wrong argument *types* are rejected by the protocol layer (`is_error`), which indicates a caller bug.
 - Every input is validated here regardless of what the caller already checked: never trust the caller.
 - The server never prints to stdout (that is the protocol channel).
"""
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer
from pydantic import StrictBool, StrictFloat, StrictInt, ValidationError

from app.domain.travel import (
    MAX_BUDGET,
    MAX_PASSENGERS,
    DepartureTimePreference,
    TransportMode,
    TravelClass,
)
from app.domain.validation import CLASSES_BY_MODE
from app.mcp_servers.bookings import BookingStore, SeatsUnavailable, ServiceDeparted
from app.mcp_servers.contracts import (
    BOOKING_ID_RE,
    OPTION_ID_RE,
    SESSION_ID_RE,
    BookingResponse,
    ErrorCode,
    OptionResponse,
    PassengerDetail,
    SearchResponse,
)
from app.mcp_servers.inventory import MockInventory, latest_bookable_date
from app.mcp_servers.places import Place, resolve_place

_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_HHMM = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
_WINDOWS = {  # hour ranges [start, end); night wraps past midnight
    DepartureTimePreference.EARLY_MORNING: (4, 8),
    DepartureTimePreference.MORNING: (8, 12),
    DepartureTimePreference.AFTERNOON: (12, 16),
    DepartureTimePreference.EVENING: (16, 20),
    DepartureTimePreference.NIGHT: (20, 4),
}


class _Reject(Exception):
    """Internal: a validation failure that becomes a structured error response."""

    def __init__(self, code: ErrorCode, message: str, candidates: tuple[str, ...] = ()):
        super().__init__(message)
        self.code, self.message, self.candidates = code, message, candidates


@dataclass(frozen=True)
class _Query:
    origin: Place
    destination: Place
    date: date
    passengers: int
    travel_class: TravelClass | None
    window: DepartureTimePreference | None
    budget: float | None
    deadline: time | None


def _in_window(t: time, pref: DepartureTimePreference) -> bool:
    start, end = (h * 60 for h in _WINDOWS[pref])
    minutes = t.hour * 60 + t.minute
    return start <= minutes < end if start < end else (minutes >= start or minutes < end)


def _place(label: str, value: Any) -> Place:
    if not isinstance(value, str) or not value.strip() or len(value) > 80:
        raise _Reject(ErrorCode.INVALID_INPUT, f"{label} must be a place name of at most 80 characters.")
    res = resolve_place(value)
    if res.place is not None:
        return res.place
    if res.error_code is ErrorCode.AMBIGUOUS_LOCATION:
        raise _Reject(ErrorCode.AMBIGUOUS_LOCATION, f"“{value.strip()}” matches more than one place.", res.candidates)
    raise _Reject(ErrorCode.UNKNOWN_LOCATION, f"“{value.strip()}” is not a place this provider serves.", res.candidates)


def _enum(label: str, enum_cls: Any, value: Any) -> Any:
    try:
        return enum_cls(value)
    except (ValueError, TypeError):
        options = ", ".join(m.value for m in enum_cls)
        raise _Reject(ErrorCode.INVALID_INPUT, f"{label} must be one of: {options}.") from None


def _parse_query(
    mode: TransportMode, now: datetime, origin: Any, destination: Any, travel_date: Any, passenger_count: Any,
    travel_class: Any = None, departure_time_preference: Any = None, budget: Any = None, arrival_deadline: Any = None,
) -> _Query:
    o, d = _place("origin", origin), _place("destination", destination)
    if o == d:
        raise _Reject(ErrorCode.INVALID_INPUT, "Origin and destination are the same place.")

    if not isinstance(travel_date, str) or not _ISO_DATE.fullmatch(travel_date.strip()):
        raise _Reject(ErrorCode.INVALID_INPUT, "travel_date must be a date formatted YYYY-MM-DD.")
    try:
        day = date.fromisoformat(travel_date.strip())
    except ValueError:
        raise _Reject(ErrorCode.INVALID_INPUT, "travel_date is not a real calendar date.") from None
    if day < now.date():
        raise _Reject(ErrorCode.INVALID_INPUT, "travel_date is in the past.")
    if day > latest_bookable_date(now):
        raise _Reject(ErrorCode.INVALID_INPUT, "travel_date is more than 365 days away.")

    if isinstance(passenger_count, bool) or not isinstance(passenger_count, int) or not 1 <= passenger_count <= MAX_PASSENGERS:
        raise _Reject(ErrorCode.INVALID_INPUT, f"passenger_count must be a whole number from 1 to {MAX_PASSENGERS}.")

    cls = None
    if travel_class is not None:
        cls = _enum("travel_class", TravelClass, travel_class)
        if cls not in CLASSES_BY_MODE[mode]:
            allowed = ", ".join(sorted(c.value for c in CLASSES_BY_MODE[mode]))
            raise _Reject(ErrorCode.INVALID_INPUT, f"travel_class '{cls.value}' does not exist for {mode.value} (options: {allowed}).")

    window = None if departure_time_preference is None else _enum("departure_time_preference", DepartureTimePreference, departure_time_preference)

    if budget is not None and (isinstance(budget, bool) or not isinstance(budget, (int, float)) or not 0 < budget <= MAX_BUDGET):
        raise _Reject(ErrorCode.INVALID_INPUT, "budget must be a positive amount in INR.")

    deadline = None
    if arrival_deadline is not None:
        m = _HHMM.fullmatch(arrival_deadline.strip()) if isinstance(arrival_deadline, str) else None
        if not m:
            raise _Reject(ErrorCode.INVALID_INPUT, "arrival_deadline must be a 24-hour time formatted HH:MM.")
        deadline = time(int(m.group(1)), int(m.group(2)))

    return _Query(o, d, day, passenger_count, cls, window, None if budget is None else float(budget), deadline)


def provider_now() -> datetime:
    return datetime.now(ZoneInfo(os.environ.get("MOCK_PROVIDER_TZ", "Asia/Kolkata")))


def create_server(*, store: BookingStore | None = None, now_fn: Callable[[], datetime] | None = None) -> MCPServer:
    """Build the MCP server. Dependencies are injectable so tests control the clock and the database."""
    store = store or BookingStore()
    now_fn = now_fn or provider_now
    inventory = MockInventory(store.booked_seats, now_fn)
    server = MCPServer(
        "mock-travel-provider",
        instructions=(
            "Mock train, flight and bus inventory with simulated bookings. Data is generated, not real. "
            "book_ticket only acts when user_confirmed is exactly true."
        ),
        log_level="WARNING",
    )

    def search(mode: TransportMode, **args: Any) -> SearchResponse:
        try:
            q = _parse_query(mode, now_fn(), **args)
        except _Reject as e:
            return SearchResponse.failure(e.code, e.message, e.candidates)

        offers = inventory.offers(mode, q.origin, q.destination, q.date)
        options = []
        for offer in offers:
            o = offer.option
            if o.seats_available < q.passengers:
                continue
            if q.travel_class and o.travel_class is not q.travel_class:
                continue
            if q.window and not _in_window(o.departure_time, q.window):
                continue
            if q.budget is not None and o.fare_per_passenger > q.budget:
                continue
            if q.deadline and (o.arrival_day_offset > 0 or o.arrival_time > q.deadline):
                continue
            options.append(o.model_copy(update={"total_fare": round(o.fare_per_passenger * q.passengers, 2)}))
        return SearchResponse(
            ok=True, options=options, unfiltered_count=len(offers),
            resolved_origin=q.origin.base_name, resolved_destination=q.destination.base_name,
        )

    @server.tool()
    def search_trains(
        origin: str, destination: str, travel_date: str, passenger_count: StrictInt,
        travel_class: str | None = None, departure_time_preference: str | None = None, budget: StrictInt | StrictFloat | None = None,
    ) -> SearchResponse:
        """Search train options. travel_date is YYYY-MM-DD. budget is the maximum fare per passenger in INR.
        Each option is one train in one class; seats are net of existing bookings."""
        return search(TransportMode.TRAIN, origin=origin, destination=destination, travel_date=travel_date,
                      passenger_count=passenger_count, travel_class=travel_class,
                      departure_time_preference=departure_time_preference, budget=budget)

    @server.tool()
    def search_flights(
        origin: str, destination: str, travel_date: str, passenger_count: StrictInt,
        departure_time_preference: str | None = None, arrival_deadline: str | None = None, budget: StrictInt | StrictFloat | None = None,
    ) -> SearchResponse:
        """Search flight options. arrival_deadline is the latest same-day arrival as HH:MM (24h).
        Only places with an airport, and routes of at least 250 km, have flights."""
        return search(TransportMode.FLIGHT, origin=origin, destination=destination, travel_date=travel_date,
                      passenger_count=passenger_count, departure_time_preference=departure_time_preference,
                      arrival_deadline=arrival_deadline, budget=budget)

    @server.tool()
    def search_buses(
        origin: str, destination: str, travel_date: str, passenger_count: StrictInt,
        departure_time_preference: str | None = None, budget: StrictInt | StrictFloat | None = None,
    ) -> SearchResponse:
        """Search bus options."""
        return search(TransportMode.BUS, origin=origin, destination=destination, travel_date=travel_date,
                      passenger_count=passenger_count, departure_time_preference=departure_time_preference, budget=budget)

    @server.tool()
    def get_trip_details(option_id: str) -> OptionResponse:
        """Details of one option returned by a search, including current seat availability."""
        if not isinstance(option_id, str) or not OPTION_ID_RE.fullmatch(option_id):
            return OptionResponse.failure(ErrorCode.INVALID_INPUT, "option_id is not in a valid format.")
        offer = inventory.get_offer(option_id)
        if offer is None:
            return OptionResponse.failure(ErrorCode.OPTION_NOT_FOUND, "No such travel option.")
        return OptionResponse(ok=True, option=offer.option)

    @server.tool()
    def book_ticket(
        session_id: str, option_id: str, passenger_details: list[dict[str, Any]], user_confirmed: StrictBool = False
    ) -> BookingResponse:
        """Book an option (simulated). user_confirmed MUST be exactly true, meaning the end user explicitly agreed
        to this booking. Idempotent per (session_id, option_id): repeating returns the original booking with
        duplicate=true. passenger_details: [{name, age, gender?}], mock data only."""
        # The confirmation gate comes first: without it nothing else is evaluated and nothing can change.
        if user_confirmed is not True:
            return BookingResponse.failure(ErrorCode.NOT_CONFIRMED, "Booking requires explicit user confirmation (user_confirmed=true).")

        if not isinstance(session_id, str) or not SESSION_ID_RE.fullmatch(session_id):
            return BookingResponse.failure(ErrorCode.INVALID_INPUT, "session_id is not in a valid format.")
        if not isinstance(option_id, str) or not OPTION_ID_RE.fullmatch(option_id):
            return BookingResponse.failure(ErrorCode.INVALID_INPUT, "option_id is not in a valid format.")
        if not isinstance(passenger_details, list) or not 1 <= len(passenger_details) <= MAX_PASSENGERS:
            return BookingResponse.failure(ErrorCode.INVALID_INPUT, f"Provide between 1 and {MAX_PASSENGERS} passengers.")
        try:
            passengers = [PassengerDetail.model_validate(p) for p in passenger_details]
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(part) for part in first["loc"])
            return BookingResponse.failure(ErrorCode.INVALID_INPUT, f"Invalid passenger detail ({where}): {first['msg']}.")

        offer = inventory.get_offer(option_id)
        if offer is None:
            return BookingResponse.failure(ErrorCode.OPTION_NOT_FOUND, "No such travel option.")
        try:
            booking, duplicate = store.book(session_id=session_id, offer=offer, passengers=passengers, now=now_fn())
        except ServiceDeparted:
            return BookingResponse.failure(ErrorCode.INVALID_INPUT, "This service has already departed.")
        except SeatsUnavailable as exc:
            return BookingResponse.failure(ErrorCode.INSUFFICIENT_SEATS, f"Only {exc.available} seat(s) left on this option.")
        return BookingResponse(ok=True, booking=booking, duplicate=duplicate)

    @server.tool()
    def get_booking_status(booking_id: str) -> BookingResponse:
        """Status and details of a booking made through book_ticket."""
        if not isinstance(booking_id, str) or not BOOKING_ID_RE.fullmatch(booking_id):
            return BookingResponse.failure(ErrorCode.INVALID_INPUT, "booking_id is not in a valid format.")
        booking = store.get(booking_id)
        if booking is None:
            return BookingResponse.failure(ErrorCode.BOOKING_NOT_FOUND, "No such booking.")
        return BookingResponse(ok=True, booking=booking)

    return server


def main() -> None:
    store = BookingStore(os.environ.get("MOCK_PROVIDER_DB", ":memory:"))
    create_server(store=store).run("stdio")


if __name__ == "__main__":
    main()
