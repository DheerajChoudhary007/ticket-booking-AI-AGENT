"""Builds the assistant's reply text deterministically from the turn's outcome. Everything shown comes from
validated state, never from model-written text, so the assistant cannot invent trip details."""
from datetime import date, time
from enum import StrEnum
from typing import Any

from app.agent.clarification import Question
from app.agent.schemas import Intent
from app.domain.issues import FieldIssue
from app.domain.merge import MergeResult
from app.domain.travel import FIELD_LABELS, TravelClass, TravelRequest


_CLASS_LABELS = {
    TravelClass.AC_1_TIER: "AC 1-tier",
    TravelClass.AC_2_TIER: "AC 2-tier",
    TravelClass.AC_3_TIER: "AC 3-tier",
    TravelClass.AC: "AC",
    TravelClass.NON_AC: "non-AC",
}

_NOT_YET = {
    Intent.SELECT_OPTION: "There are no travel options to choose from yet.",
    Intent.CONFIRM_BOOKING: "There’s no booking waiting for confirmation, and nothing has been booked.",
    Intent.DECLINE_BOOKING: "Okay, nothing has been booked.",
    Intent.PROVIDE_PASSENGER_DETAILS: "I’m not collecting passenger details yet.",
    Intent.CHECK_BOOKING_STATUS: "You can look up a simulated booking using its booking ID.",
}


def format_value(field: str, value: Any) -> str:
    if isinstance(value, date):
        return f"{value:%a} {value.day} {value:%b %Y}"
    if isinstance(value, time):
        return f"{value:%H:%M}"
    if isinstance(value, list):
        return ", ".join(value)
    if field == "budget":
        return f"₹{value:,.0f} per passenger"
    if field == "passenger_count":
        return f"{value} passenger{'s' if value != 1 else ''}"
    if isinstance(value, TravelClass):
        return _CLASS_LABELS.get(value, value.value.replace("_", " "))
    if isinstance(value, StrEnum):
        return value.value.replace("_", " ")
    return str(value)


def describe_request(req: TravelRequest) -> str:
    """One-line summary of what we currently know, e.g. 'Jaipur → Delhi · train · Sun 22 Nov 2026 · 2 passengers'."""
    parts: list[str] = []
    if req.origin and req.destination:
        parts.append(f"{req.origin} → {req.destination}")
    elif req.origin:
        parts.append(f"from {req.origin}")
    elif req.destination:
        parts.append(f"to {req.destination}")
    if req.transport_mode:
        parts.append(format_value("transport_mode", req.transport_mode))
    if req.travel_date:
        parts.append(format_value("travel_date", req.travel_date))
    if req.passenger_count:
        parts.append(format_value("passenger_count", req.passenger_count))
    if req.departure_time_preference:
        parts.append(f"{format_value('departure_time_preference', req.departure_time_preference)} departure")
    if req.arrival_deadline:
        parts.append(f"arrive by {format_value('arrival_deadline', req.arrival_deadline)}")
    if req.travel_class:
        parts.append(format_value("travel_class", req.travel_class))
    if req.budget:
        parts.append(f"budget {format_value('budget', req.budget)}")
    if req.seat_preference:
        parts.append(f"{format_value('seat_preference', req.seat_preference)} seat")
    if req.special_requirements:
        parts.append(f"requirements: {format_value('special_requirements', req.special_requirements)}")
    return " · ".join(parts)


def change_sentences(merge: MergeResult) -> list[str]:
    """Tell the user about corrections and automatic removals so nothing changes silently."""
    out: list[str] = []
    for field in merge.cleared:
        out.append(f"I’ve removed your {FIELD_LABELS[field]}.")
    for change in merge.changed:
        label = FIELD_LABELS[change.field]
        if change.field == "special_requirements":
            out.append(f"I’ve added to your special requirements: {format_value(change.field, change.new)}.")
        else:
            out.append(
                f"I’ve updated your {label} to {format_value(change.field, change.new)} "
                f"(it was {format_value(change.field, change.old)})."
            )
    for dropped in merge.dropped:
        out.append(
            f"I’ve cleared your {FIELD_LABELS[dropped.field]} ({format_value(dropped.field, dropped.value)}) "
            f"because it’s {dropped.reason}."
        )
    return out


def _sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else text + "."


def issue_notes(blocking: list[FieldIssue], optional: list[FieldIssue]) -> list[str]:
    notes = [_sentence(issue.message) for issue in blocking]
    notes += [f"{_sentence(issue.message)} I’ve skipped that, since it’s optional." for issue in optional]
    return notes


def _lead_in(intent: Intent, request_is_empty: bool) -> str:
    """Opening line when the message contributed no trip details."""
    if intent in _NOT_YET:
        return _NOT_YET[intent]
    if request_is_empty and intent in (Intent.GENERAL_QUESTION, Intent.OTHER):
        return "Hi! I can help you search for train, bus and flight tickets."
    return "I didn’t catch any new trip details."


def compose_reply(
    *,
    request: TravelRequest,
    merge: MergeResult,
    intent: Intent,
    notes: list[str],
    question: Question | None,
) -> str:
    notes = [_sentence(n) for n in notes]  # a note must never run into the next sentence
    parts = change_sentences(merge) + notes
    summary = describe_request(request)

    if not merge.any_change and not notes:
        parts.insert(0, _lead_in(intent, request_is_empty=not summary))

    if question is None:  # complete and valid
        parts.append(f"I have everything I need: {summary}.")
    else:
        if merge.any_change and summary:
            parts.append(f"So far: {summary}.")
        parts.append(question.text)
    return " ".join(parts)
