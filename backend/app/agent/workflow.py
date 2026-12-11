"""One bounded LangGraph run per chat turn. SQLite holds the state between runs."""
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import NotRequired, TypedDict

from langchain_core.language_models import BaseChatModel
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from app.agent.booking import (
    CONFIRM, DECLINE, parse_passengers, passenger_prompt, review_message, selected_option, selection_reference,
)
from app.agent.clarification import plan_question
from app.agent.extraction import ExtractionResult, extract_travel_info
from app.agent.responses import compose_reply, describe_request, issue_notes
from app.agent.schemas import Intent
from app.agent.state import BookingSummary, ConversationState, WorkflowStatus as Status
from app.db.repository import SessionRepository
from app.domain.issues import FieldIssue
from app.domain.merge import merge_travel_request
from app.domain.travel import TravelRequest
from app.domain.validation import MANDATORY_FIELDS, missing_fields, validate_request
from app.errors import ToolExecutionError, ToolTimeoutError, ToolUnavailableError
from app.mcp_client import TravelToolClient
from app.mcp_servers.contracts import BOOKING_ID_RE, Booking, PassengerDetail, TravelOption

TOOL_ERRORS = (ToolExecutionError, ToolTimeoutError, ToolUnavailableError)
SEARCH_COMMANDS = {"search again", "retry search", "refresh options"}


class TurnState(TypedDict):
    state: ConversationState
    message: str
    version: int | None
    reply: NotRequired[str]
    extraction: NotRequired[ExtractionResult]
    action: NotRequired[str]
    selection: NotRequired[str]
    passengers: NotRequired[list[PassengerDetail]]
    retry_search: NotRequired[bool]
    save: NotRequired[bool]


@dataclass(frozen=True)
class TurnContext:
    make_llm: Callable[[], BaseChatModel]
    tools: TravelToolClient
    repository: SessionRepository
    now: datetime


def _clear_selection(state: ConversationState, **updates) -> ConversationState:
    return state.model_copy(update={
        "selected_option": None, "passenger_details": [], "booking_summary": None, **updates,
    })


def _booking_message(booking: Booking) -> str:
    return (
        f"Simulated booking confirmed. Reference {booking.booking_reference}. "
        f"Booking ID {booking.booking_id}. Total ₹{booking.total_fare:,.2f}."
    )


def route_message(turn: TurnState) -> dict:
    state = turn["state"]
    status = state.workflow_status
    command = turn["message"].strip().casefold().rstrip(".!")
    if status is Status.BOOKING_PENDING:
        if command in CONFIRM | {"retry booking"}:
            return {"action": "book"}
        return {
            "action": END, "save": False,
            "reply": "The booking is awaiting a provider result. Reply “Retry booking” to recover the same booking.",
        }
    if command in CONFIRM:
        if status is Status.AWAITING_CONFIRMATION:
            return {"action": "authorize"}
        reply = (
            _booking_message(state.booking_confirmation) if state.booking_confirmation
            else "There’s no booking waiting for confirmation, and nothing has been booked."
        )
        return {"action": END, "reply": reply, "save": False}
    if command in DECLINE and status in (Status.AWAITING_CONFIRMATION, Status.COLLECTING_PASSENGERS):
        return {
            "action": END,
            "state": _clear_selection(state, workflow_status=Status.AWAITING_SELECTION, intent=Intent.DECLINE_BOOKING),
            "reply": "Booking declined. Choose another option or send new trip details.",
        }
    if command == "change passengers" and status in (Status.COLLECTING_PASSENGERS, Status.AWAITING_CONFIRMATION):
        count = state.travel_request.passenger_count
        assert count is not None
        updated = state.model_copy(update={
            "passenger_details": [], "booking_summary": None, "workflow_status": Status.COLLECTING_PASSENGERS,
        })
        return {
            "action": END, "state": updated,
            "reply": passenger_prompt(updated, remaining=count),
        }
    reference = selection_reference(command, allow_bare=status is Status.AWAITING_SELECTION)
    if reference is not None:
        return {"action": "select", "selection": reference}
    booking_id = command.removeprefix("booking status ").upper()
    if BOOKING_ID_RE.fullmatch(booking_id) or command in {"booking status", "check booking status"}:
        return {"action": "status", "selection": booking_id}
    if command in SEARCH_COMMANDS:
        return {"action": "validate", "retry_search": True, "extraction": ExtractionResult(
            intent=Intent.UPDATE_TRAVEL_REQUEST, updates=TravelRequest(), issues=[],
        )}
    if status is Status.COLLECTING_PASSENGERS:
        try:
            passengers = parse_passengers(turn["message"])
        except ValueError as exc:
            return {"action": END, "reply": str(exc), "save": False}
        if passengers is not None:
            return {"action": "passengers", "passengers": passengers}
    return {"action": "extract"}


def extract(turn: TurnState, runtime: Runtime[TurnContext]) -> dict:
    state = turn["state"]
    context = runtime.context
    assert context is not None
    result = extract_travel_info(
        context.make_llm(), turn["message"], context.now,
        current_request=state.travel_request if state.travel_request.model_dump(exclude_defaults=True) else None,
        awaiting=state.awaiting_fields,
    )
    return {"extraction": result, "action": "status" if result.intent is Intent.CHECK_BOOKING_STATUS else "validate"}


def _split_issues(issues: list[FieldIssue]) -> tuple[list[FieldIssue], list[FieldIssue]]:
    blocking: dict[str, FieldIssue] = {}
    optional: list[FieldIssue] = []
    for issue in issues:
        if issue.field in MANDATORY_FIELDS:
            blocking.setdefault(issue.field, issue)
        else:
            optional.append(issue)
    return list(blocking.values()), optional


def validate_trip(turn: TurnState, runtime: Runtime[TurnContext]) -> dict:
    state = turn["state"]
    extraction = turn["extraction"]
    context = runtime.context
    assert context is not None
    current = state.travel_request
    if state.workflow_status is Status.BOOKED and extraction.intent is Intent.NEW_TRAVEL_REQUEST:
        current = TravelRequest()
    merge = merge_travel_request(current, extraction.updates, extraction.cleared)
    blocking, optional = _split_issues([*extraction.issues, *validate_request(merge.request, context.now.date())])
    missing = missing_fields(merge.request)
    question = plan_question(missing, blocking, state.ask_counts)
    changed = merge.request != state.travel_request
    status = state.workflow_status
    reply = compose_reply(
        request=merge.request, merge=merge, intent=extraction.intent,
        notes=issue_notes(blocking, optional), question=question,
    )
    should_search = not question and (
        changed or turn.get("retry_search") or status in (Status.COLLECTING_INFO, Status.READY_TO_SEARCH)
    )
    if turn.get("retry_search") and should_search:
        reply = f"Searching again for {describe_request(merge.request)}."
    stage_reply = None
    if question or should_search or changed:
        state = _clear_selection(state, search_results=[], booking_confirmation=None, error_message=None)
        status = Status.COLLECTING_INFO if question else Status.READY_TO_SEARCH
    elif status is Status.AWAITING_CONFIRMATION:
        stage_reply = review_message(state)
    elif status is Status.COLLECTING_PASSENGERS and state.travel_request.passenger_count:
        stage_reply = passenger_prompt(state, remaining=state.travel_request.passenger_count - len(state.passenger_details))
    elif status is Status.AWAITING_SELECTION:
        stage_reply = "Choose an option by number or ID, or tell me what you’d like to change about the trip."
    elif status in (Status.SEARCH_FAILED, Status.NO_RESULTS):
        stage_reply = "Change your trip details or reply “Search again” to retry."
    if stage_reply:
        reply = " ".join([*issue_notes([], optional), stage_reply])

    updated = state.model_copy(update={
        "intent": extraction.intent, "travel_request": merge.request, "missing_fields": missing,
        "issues": [*blocking, *optional], "awaiting_fields": list(question.fields) if question else [],
        "ask_counts": {question.key: question.ask_number} if question else {}, "workflow_status": status,
    })
    return {"state": updated, "reply": reply, "action": "search" if should_search else END}


def search(turn: TurnState, runtime: Runtime[TurnContext]) -> dict:
    state = turn["state"]
    request = state.travel_request
    context = runtime.context
    assert context is not None
    try:
        response = context.tools.search_for_request(request)
    except TOOL_ERRORS:
        problem = "The travel search service is temporarily unavailable. Reply “Search again” to retry."
        return {"state": state.model_copy(update={"workflow_status": Status.SEARCH_FAILED, "error_message": problem}),
                "reply": f"{turn['reply']} {problem}"}
    if not response.ok:
        assert response.error is not None
        problem = response.error.message
        if response.error.candidates:
            problem += " Did you mean " + ", ".join(response.error.candidates) + "?"
        return {"state": state.model_copy(update={"workflow_status": Status.SEARCH_FAILED, "error_message": problem}),
                "reply": f"{turn['reply']} {problem} You can correct the trip details and search again."}

    assert request.passenger_count is not None
    ordered = sorted(response.options, key=lambda o: (o.fare_per_passenger, o.departure_time, o.option_id))
    options: dict[str, TravelOption] = {}
    for option in ordered:
        if (
            option.mode is request.transport_mode and option.travel_date == request.travel_date
            and option.seats_available >= request.passenger_count
            and option.origin == (response.resolved_origin or request.origin)
            and option.destination == (response.resolved_destination or request.destination)
        ):
            options.setdefault(option.option_id, option.model_copy(update={
                "total_fare": round(option.fare_per_passenger * request.passenger_count, 2),
            }))
    results = list(options.values())
    status = Status.AWAITING_SELECTION if results else Status.NO_RESULTS
    if results:
        lines = [
            f"{i}. {opt.service_name} at {opt.departure_time:%H:%M} · "
            f"{opt.travel_class.value.replace('_', ' ')} · ₹{opt.total_fare:,.2f} total"
            for i, opt in enumerate(results, 1)
        ]
        reply = "\n".join([f"{turn['reply']} Choose a mock option by number or ID.", *lines])
    else:
        reply = f"{turn['reply']} No options match. Try changing the trip details or preferences."
    return {"state": state.model_copy(update={"search_results": results, "workflow_status": status}), "reply": reply}


def select(turn: TurnState) -> dict:
    state = turn["state"]
    if state.workflow_status not in (Status.AWAITING_SELECTION, Status.COLLECTING_PASSENGERS, Status.AWAITING_CONFIRMATION):
        return {"reply": "Search for a trip first so I have options to show you.", "save": False}
    option = selected_option(state.search_results, turn["selection"])
    if option is None:
        return {"reply": "Choose a valid number or option ID from the current search results.", "save": False}
    count = state.travel_request.passenger_count
    assert count is not None
    updated = _clear_selection(
        state, selected_option=option, workflow_status=Status.COLLECTING_PASSENGERS,
        intent=Intent.SELECT_OPTION, error_message=None,
    )
    return {"state": updated, "reply": passenger_prompt(updated, remaining=count)}


def collect_passengers(turn: TurnState) -> dict:
    state = turn["state"]
    option = state.selected_option
    count = state.travel_request.passenger_count
    assert option is not None and count is not None
    passengers = [*state.passenger_details, *turn["passengers"]]
    if len(passengers) > count:
        return {"reply": f"Please send details for the remaining {count - len(state.passenger_details)} passenger(s).",
                "save": False}
    updated = state.model_copy(update={"passenger_details": passengers, "intent": Intent.PROVIDE_PASSENGER_DETAILS})
    if len(passengers) < count:
        return {"state": updated, "reply": passenger_prompt(updated, remaining=count - len(passengers))}
    summary = BookingSummary(
        option=option, passengers=passengers, total_fare=round(option.fare_per_passenger * count, 2),
    )
    updated = updated.model_copy(update={"booking_summary": summary, "workflow_status": Status.AWAITING_CONFIRMATION})
    return {"state": updated, "reply": review_message(updated)}


def authorize(turn: TurnState, runtime: Runtime[TurnContext]) -> dict:
    """Claim the exact review before executing the external side effect."""
    context = runtime.context
    assert context is not None
    pending = turn["state"].model_copy(update={
        "user_message": turn["message"], "intent": Intent.CONFIRM_BOOKING, "workflow_status": Status.BOOKING_PENDING,
    })
    saved = context.repository.save(pending, expected_version=turn["version"])
    return {"state": saved.state, "version": saved.version}


def book(turn: TurnState, runtime: Runtime[TurnContext]) -> dict:
    state = turn["state"]
    summary = state.booking_summary
    context = runtime.context
    assert summary is not None and context is not None and state.workflow_status is Status.BOOKING_PENDING
    try:
        response = context.tools.book_ticket(
            session_id=state.session_id, option_id=summary.option.option_id,
            passengers=summary.passengers, user_confirmed=True,
        )
    except TOOL_ERRORS:
        response = None
    if response is not None and not response.ok:
        assert response.error is not None
        problem = f"{response.error.message} Reply “Search again” for available options."
        updated = _clear_selection(state, search_results=[], workflow_status=Status.SEARCH_FAILED, error_message=problem)
        return {"state": updated, "reply": problem}
    booking = response.booking if response else None
    safe_match = (
        booking is not None and booking.session_id == state.session_id
        and booking.option_id == booking.option.option_id == summary.option.option_id
        and (response.duplicate or (
            booking.passengers == summary.passengers and booking.total_fare == summary.total_fare
        ))
    )
    if not safe_match:
        return {"reply": "The provider did not verify the booking outcome. Reply “Retry booking” to recover it.",
                "save": False}

    assert booking is not None and response is not None
    updated = _clear_selection(
        state, search_results=[], selected_option=booking.option, passenger_details=booking.passengers,
        booking_confirmation=booking, workflow_status=Status.BOOKED, error_message=None,
    )
    reply = _booking_message(booking)
    if response.duplicate:
        reply = "The provider returned the existing booking for this option. " + reply
    return {"state": updated, "reply": reply}


def lookup_booking(turn: TurnState, runtime: Runtime[TurnContext]) -> dict:
    state = turn["state"]
    context = runtime.context
    assert context is not None
    booking_id = turn.get("selection", "")
    if not BOOKING_ID_RE.fullmatch(booking_id):
        booking_id = state.booking_confirmation.booking_id if state.booking_confirmation else ""
    if not booking_id:
        return {"reply": "Send “Booking status” followed by your booking ID.", "save": False}
    booking = context.repository.get_booking(booking_id)
    if booking is None:
        try:
            response = context.tools.get_booking_status(booking_id)
        except TOOL_ERRORS:
            return {"reply": "Booking status is temporarily unavailable. Try again in a moment.", "save": False}
        booking = response.booking if response.ok else None
    if booking is None or booking.booking_id != booking_id or booking.session_id != state.session_id:
        return {"reply": "I couldn’t find that booking in this session.", "save": False}
    return {"reply": _booking_message(booking), "save": False}


def _action(turn: TurnState) -> str:
    return turn["action"]


workflow = (
    StateGraph(TurnState, context_schema=TurnContext)
    .add_node("route", route_message)
    .add_node("extract", extract)
    .add_node("validate", validate_trip)
    .add_node("search", search)
    .add_node("select", select)
    .add_node("passengers", collect_passengers)
    .add_node("authorize", authorize)
    .add_node("book", book)
    .add_node("status", lookup_booking)
    .add_edge(START, "route")
    .add_conditional_edges("route", _action, [END, "extract", "validate", "select", "passengers", "authorize", "book", "status"])
    .add_conditional_edges("extract", _action, ["validate", "status"])
    .add_conditional_edges("validate", _action, ["search", END])
    .add_edge("authorize", "book")
    .add_edge("search", END)
    .add_edge("select", END)
    .add_edge("passengers", END)
    .add_edge("book", END)
    .add_edge("status", END)
    .compile()
)
