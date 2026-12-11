"""Deterministic interpretation of selection, passenger details, and confirmation."""
import re

from pydantic import ValidationError

from app.agent.state import ConversationState
from app.mcp_servers.contracts import OPTION_ID_RE, PassengerDetail, TravelOption

CONFIRM = {"confirm booking", "book it", "yes, book it", "yes book it", "yes, confirm booking"}
DECLINE = {"no", "no thanks", "no, thanks", "decline booking", "cancel booking", "don't book"}
SELECTION = re.compile(r"(?:(?:please )?(?:select|choose|pick|take|i'll take)\s+(?:the )?)?(?:option\s*)?(#?\d{1,3}|[a-z0-9-]+)(?:\s+please)?")
ORDINALS = {"first": "1", "second": "2", "third": "3", "fourth": "4", "fifth": "5"}
PASSENGER = re.compile(r"(.+?)(?:,\s*(?:age[d]?\s+)?|\s+age[d]?\s+)([0-9]{1,3})(?:\s+years? old)?", re.IGNORECASE)


def selection_reference(command: str, *, allow_bare: bool) -> str | None:
    match = SELECTION.fullmatch(command)
    if match is None:
        return None
    reference = match[1]
    if OPTION_ID_RE.fullmatch(reference.upper()):
        return reference.upper()
    explicit = match.start(1) > 0 or reference.startswith("#")
    if not allow_bare and not explicit:
        return None
    index = ORDINALS.get(reference, reference.lstrip("#"))
    if index.isascii() and index.isdecimal():
        return index
    return "" if explicit else None


def selected_option(results: list[TravelOption], reference: str) -> TravelOption | None:
    if reference.isascii() and reference.isdecimal():
        index = int(reference)
        return results[index - 1] if 1 <= index <= len(results) else None
    return next((option for option in results if option.option_id == reference), None)


def parse_passengers(message: str) -> list[PassengerDetail] | None:
    """Read mock name/age pairs as entered, allowing multiple passengers in one reply."""
    prefix, separator, tail = message.partition(":")
    explicit = bool(separator and prefix.strip().lower() in {"passenger", "passengers"})
    entries = re.split(r"\s*(?:;|\n|\band\b)\s*", tail if explicit else message, flags=re.IGNORECASE)
    matches = [PASSENGER.fullmatch(entry.strip()) for entry in entries]
    if not explicit and not any(matches):
        return None
    if not all(matches):
        raise ValueError("Please give a mock name and age for each passenger.")
    try:
        return [PassengerDetail(name=match[1], age=int(match[2])) for match in matches if match]
    except ValidationError:
        raise ValueError("Use a mock name and an age from 0 to 120 for each passenger.") from None


def passenger_prompt(state: ConversationState, *, remaining: int) -> str:
    option = state.selected_option
    assert option is not None
    return (
        f"Selected {option.service_name}, departing at {option.departure_time:%H:%M}. "
        f"Send mock names and ages for {remaining} passenger(s), for example “Alex Demo, 30”. "
        "Separate multiple passengers with a semicolon."
    )


def review_message(state: ConversationState) -> str:
    summary = state.booking_summary
    assert summary is not None
    option = summary.option
    passengers = ", ".join(f"{p.name} ({p.age})" for p in summary.passengers)
    return (
        f"Review your simulated booking for {option.service_name} from {option.origin} to {option.destination} "
        f"on {option.travel_date:%d %b %Y} at {option.departure_time:%H:%M}. "
        f"Passengers are {passengers}. The total is ₹{summary.total_fare:,.2f}. "
        "Reply “Confirm booking” to book or “Decline booking” to return to the options."
    )
