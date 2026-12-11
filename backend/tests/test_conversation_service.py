"""Multi-turn behaviour of the whole pipeline: extract -> merge -> validate -> clarify -> persist.
The LLM is scripted per turn, so each test reads like a conversation."""
from datetime import date, datetime

import pytest

from app.agent.schemas import TravelExtraction as Ex
from app.agent.state import WorkflowStatus
from app.db.database import Database
from app.db.repository import SessionRepository
from app.domain.travel import TravelRequest
from app.errors import LLMError, SessionConflictError
from app.services.conversation_service import ConversationService
from tests.conftest import FIXED_NOW, StubLLM

TRIP = dict(origin="Jaipur", destination="Delhi", transport_mode="train", travel_date_text="tomorrow", passenger_count=2)


@pytest.fixture
def turn(tools):
    def send(db, stub, message="hi", sid="s1", now=FIXED_NOW):
        with db.session() as s:
            return ConversationService(lambda: stub, SessionRepository(s), lambda: now, tools).handle_message(sid, message)

    return send


def stored(db, sid="s1"):
    with db.session() as s:
        return SessionRepository(s).get(sid)


def ready_session(turn, db, **extra):
    """A session that already holds a complete trip: Jaipur -> Delhi, train, Sun 22 Nov 2026, 2 passengers."""
    stub = StubLLM(structured=[Ex(intent="new_travel_request", **{**TRIP, **extra})])
    r = turn(db, stub)
    assert r.state.workflow_status in (WorkflowStatus.AWAITING_SELECTION, WorkflowStatus.NO_RESULTS)
    return r


# ------------------------------------------------------------------ gathering information
def test_incomplete_request_asks_one_focused_question(db, turn):
    r = turn(db, StubLLM(structured=[Ex(intent="new_travel_request", origin="Jaipur", destination="Delhi", transport_mode="train")]))
    assert r.message == "So far: Jaipur → Delhi · train. What date would you like to travel?"
    s = r.state
    assert s.workflow_status is WorkflowStatus.COLLECTING_INFO
    assert s.missing_fields == ["travel_date", "passenger_count"]
    assert s.awaiting_fields == ["travel_date"] and s.ask_counts == {"travel_date": 1}


def test_a_greeting_gets_an_introduction_and_the_route_question(db, turn):
    r = turn(db, StubLLM(structured=[Ex(intent="other")]))
    assert r.message == "Hi! I can help you search for train, bus and flight tickets. Where are you travelling from, and where to?"
    assert r.state.awaiting_fields == ["origin", "destination"]


def test_details_accumulate_across_turns_until_ready(db, turn):
    stub = StubLLM(
        structured=[
            Ex(intent="new_travel_request", origin="Jaipur", destination="Delhi"),
            Ex(intent="provide_information", transport_mode="train", travel_date_text="tomorrow"),
            Ex(intent="provide_information", passenger_count=2),
        ]
    )
    r1, r2, r3 = (turn(db, stub, m) for m in ("Jaipur to Delhi", "train, tomorrow", "2 of us"))
    assert r1.state.awaiting_fields == ["transport_mode"]
    assert r2.state.awaiting_fields == ["passenger_count"] and r2.state.travel_request.origin == "Jaipur"  # preserved
    assert r3.state.workflow_status is WorkflowStatus.AWAITING_SELECTION
    assert r3.message.startswith("I have everything I need: Jaipur → Delhi · train · Sun 22 Nov 2026 · 2 passengers.")
    assert r3.state.awaiting_fields == [] and r3.state.ask_counts == {} and r3.state.missing_fields == []
    assert r3.version == 3


def test_the_session_is_not_restarted_when_missing_info_arrives(db, turn):
    stub = StubLLM(structured=[Ex(origin="Jaipur"), Ex(destination="Delhi")])
    turn(db, stub)
    r = turn(db, stub)
    assert (r.state.travel_request.origin, r.state.travel_request.destination) == ("Jaipur", "Delhi")


def test_extraction_is_given_the_known_details_and_the_pending_question(db, turn):
    stub = StubLLM(structured=[Ex(origin="Jaipur", destination="Delhi", transport_mode="train"), Ex(passenger_count=2)])
    turn(db, stub, "first")
    turn(db, stub, "2")
    system = stub.calls[1][0].content
    assert '"origin":"Jaipur"' in system and "just asked the user about: travel_date" in system


def test_extraction_gets_no_known_details_block_for_a_brand_new_session(db, turn):
    stub = StubLLM(structured=[Ex()])
    turn(db, stub)
    assert "Already known" not in stub.calls[0][0].content


# ------------------------------------------------------------------ not repeating questions
def test_an_unanswered_question_is_rephrased_each_time_then_resets_on_progress(db, turn):
    base = Ex(origin="Jaipur", destination="Delhi", transport_mode="train", passenger_count=2)
    stub = StubLLM(structured=[base, Ex(intent="other"), Ex(intent="other"), Ex(intent="other"), Ex(travel_date_text="tomorrow")])
    asked = [turn(db, stub, m).message for m in ("a", "b", "c", "d")]
    questions = [m.split(". ")[-1] for m in asked]
    assert len(set(questions)) == 3 and questions[2] == questions[3]  # 3 phrasings, then capped at the last one
    assert "What date would you like to travel?" in asked[0]
    assert "“tomorrow” or “5 December”" in asked[1]
    r = turn(db, stub, "tomorrow")
    assert r.state.workflow_status is WorkflowStatus.AWAITING_SELECTION and r.state.ask_counts == {}


def test_counter_restarts_when_a_different_question_comes_up(db, turn):
    stub = StubLLM(structured=[Ex(origin="Jaipur", destination="Delhi"), Ex(intent="other"), Ex(transport_mode="train"), Ex(intent="other")])
    turn(db, stub)  # asks transport_mode (1)
    assert turn(db, stub).state.ask_counts == {"transport_mode": 2}
    assert turn(db, stub).state.ask_counts == {"travel_date": 1}  # progress: new question, fresh counter
    assert turn(db, stub).state.ask_counts == {"travel_date": 2}


# ------------------------------------------------------------------ corrections
def test_correction_overrides_and_is_reported(db, turn):
    ready_session(turn, db)
    r = turn(db, StubLLM(structured=[Ex(intent="update_travel_request", travel_date_text="day after tomorrow")]))
    assert "I’ve updated your travel date to Mon 23 Nov 2026 (it was Sun 22 Nov 2026)." in r.message
    assert r.state.travel_request.travel_date == date(2026, 11, 23)
    assert r.state.workflow_status is WorkflowStatus.AWAITING_SELECTION  # still complete: nothing to re-ask
    assert r.state.travel_request.origin == "Jaipur"


def test_a_correction_can_land_mid_collection(db, turn):
    stub = StubLLM(structured=[Ex(origin="Jaipur", destination="Delhi"), Ex(intent="update_travel_request", destination="Agra")])
    turn(db, stub)
    r = turn(db, stub)
    assert "I’ve updated your destination to Agra (it was Delhi)." in r.message
    assert r.state.travel_request.destination == "Agra" and r.state.awaiting_fields == ["transport_mode"]


def test_retracting_an_optional_preference(db, turn):
    ready_session(turn, db, budget=1500)
    r = turn(db, StubLLM(structured=[Ex(intent="update_travel_request", fields_to_clear=["budget"])]))
    assert "I’ve removed your budget." in r.message and r.state.travel_request.budget is None
    assert r.state.workflow_status is WorkflowStatus.AWAITING_SELECTION


def test_retracting_a_mandatory_field_makes_it_missing_again(db, turn):
    ready_session(turn, db)
    r = turn(db, StubLLM(structured=[Ex(intent="update_travel_request", fields_to_clear=["travel_date"])]))
    assert r.state.workflow_status is WorkflowStatus.COLLECTING_INFO
    assert r.state.missing_fields == ["travel_date"] and r.message.endswith("What date would you like to travel?")


def test_incompatible_class_is_cleared_when_the_mode_changes(db, turn):
    ready_session(turn, db, transport_mode="flight", travel_class="business")
    r = turn(db, StubLLM(structured=[Ex(intent="update_travel_request", transport_mode="train")]))
    assert "I’ve cleared your class (business) because it’s not available for train." in r.message
    assert r.state.travel_request.travel_class is None and r.state.workflow_status is WorkflowStatus.AWAITING_SELECTION


# ------------------------------------------------------------------ invalid and ambiguous input
def test_a_rejected_new_value_blocks_asks_again_and_keeps_the_old_value(db, turn):
    ready_session(turn, db)
    r = turn(db, StubLLM(structured=[Ex(intent="update_travel_request", travel_date_text="20 November", travel_date="2026-11-20")]))
    assert "2026-11-20 is in the past (today is 2026-11-21)." in r.message
    assert r.message.endswith("What date would you like to travel?")
    assert r.state.workflow_status is WorkflowStatus.COLLECTING_INFO
    assert r.state.travel_request.travel_date == date(2026, 11, 22)  # the valid earlier date is not lost
    assert [i.code.value for i in r.state.issues] == ["date_in_past"]


def test_issue_is_forgotten_once_the_user_answers(db, turn):
    ready_session(turn, db)
    stub = StubLLM(structured=[Ex(travel_date="2026-11-20"), Ex(intent="provide_information")])
    assert turn(db, stub).state.workflow_status is WorkflowStatus.COLLECTING_INFO
    r = turn(db, stub, "keep the 22nd")
    assert r.state.workflow_status is WorkflowStatus.AWAITING_SELECTION and r.state.issues == []


def test_ambiguous_date_is_flagged_and_asked(db, turn):
    r = turn(db, StubLLM(structured=[Ex(origin="Jaipur", destination="Delhi", transport_mode="train", passenger_count=2, travel_date_text="05/06", date_is_ambiguous=True)]))
    assert "can be read more than one way" in r.message and r.message.endswith("What date would you like to travel?")
    assert r.state.travel_request.travel_date is None


def test_invalid_passenger_count_is_explained_and_asked(db, turn):
    r = turn(db, StubLLM(structured=[Ex(origin="Jaipur", destination="Delhi", transport_mode="train", travel_date_text="tomorrow", passenger_count=40)]))
    assert "I couldn’t use that number of passengers: it must be at most 9. So far:" in r.message
    assert r.message.endswith("How many passengers will be travelling?")
    assert r.state.travel_request.passenger_count is None


def test_same_origin_and_destination_is_caught_after_merging(db, turn):
    ready_session(turn, db)
    r = turn(db, StubLLM(structured=[Ex(intent="update_travel_request", origin="Delhi")]))
    assert "Origin and destination are the same." in r.message
    assert r.message.endswith("Where are you travelling from, and where to?")
    assert r.state.awaiting_fields == ["origin", "destination"]


def test_invalid_optional_preference_is_reported_but_never_asked(db, turn):
    ready_session(turn, db)
    r = turn(db, StubLLM(structured=[Ex(intent="update_travel_request", budget=-5)]))
    assert "optional" in r.message and r.state.workflow_status is WorkflowStatus.AWAITING_SELECTION
    assert r.state.awaiting_fields == []


def test_a_date_that_was_valid_yesterday_is_caught_today(db, turn):
    ready_session(turn, db)  # trip date: Sun 22 Nov
    two_days_later = datetime.fromisoformat("2026-11-23T10:00:00+05:30")
    r = turn(db, StubLLM(structured=[Ex(intent="other")]), now=two_days_later)
    assert "2026-11-22 is in the past (today is 2026-11-23)." in r.message
    assert r.state.workflow_status is WorkflowStatus.COLLECTING_INFO


# ------------------------------------------------------------------ booking safety (nothing to book yet)
def test_confirming_never_books_anything(db, turn):
    ready_session(turn, db)
    r = turn(db, StubLLM(structured=[Ex(intent="confirm_booking")]), "yes, book it")
    assert r.message.startswith("There’s no booking waiting for confirmation, and nothing has been booked.")
    assert r.state.booking_confirmation is None and r.state.booking_summary is None
    assert r.state.workflow_status is WorkflowStatus.AWAITING_SELECTION


# ------------------------------------------------------------------ persistence, resumption, failure
def test_conversation_resumes_after_a_restart(tmp_path, turn):
    url = f"sqlite:///{tmp_path / 'chat.db'}"
    d1 = Database(url)
    turn(d1, StubLLM(structured=[Ex(origin="Jaipur", destination="Delhi", transport_mode="train")]))
    d1.dispose()
    d2 = Database(url)  # new process, new connections
    r = turn(d2, StubLLM(structured=[Ex(travel_date_text="tomorrow", passenger_count=2)]))
    d2.dispose()
    assert r.state.workflow_status is WorkflowStatus.AWAITING_SELECTION and r.state.travel_request.origin == "Jaipur"


def test_sessions_are_independent(db, turn):
    turn(db, StubLLM(structured=[Ex(origin="Jaipur")]), sid="a")
    turn(db, StubLLM(structured=[Ex(origin="Mumbai")]), sid="b")
    assert stored(db, "a").state.travel_request.origin == "Jaipur" and stored(db, "b").state.travel_request.origin == "Mumbai"


def test_llm_failure_leaves_the_session_exactly_as_it_was(db, turn):
    turn(db, StubLLM(structured=[Ex(origin="Jaipur", destination="Delhi")]))
    before = stored(db)
    with pytest.raises(LLMError):
        turn(db, StubLLM(exc=RuntimeError("model down")))
    after = stored(db)
    assert after.state == before.state and after.version == before.version and after.updated_at == before.updated_at


def test_llm_failure_on_the_first_message_does_not_create_a_session(db, turn):
    with pytest.raises(LLMError):
        turn(db, StubLLM(exc=RuntimeError("model down")))
    assert stored(db) is None


def test_overlapping_requests_are_detected_not_silently_overwritten(db, turn):
    turn(db, StubLLM(structured=[Ex(origin="Jaipur")]))

    def rival_request_commits_first():
        turn(db, StubLLM(structured=[Ex(destination="Delhi")]))  # lands while our turn is "in the LLM"

    with pytest.raises(SessionConflictError):
        turn(db, StubLLM(structured=[Ex(transport_mode="train")], on_invoke=rival_request_commits_first))
    s = stored(db).state.travel_request
    assert s.destination == "Delhi" and s.transport_mode is None  # the winner's write survived intact


def test_two_first_messages_racing_for_a_new_session_id(db, turn):
    def rival_creates_session():
        turn(db, StubLLM(structured=[Ex(origin="Mumbai")]), sid="new")

    with pytest.raises(SessionConflictError):
        turn(db, StubLLM(structured=[Ex(origin="Jaipur")], on_invoke=rival_creates_session), sid="new")
    assert stored(db, "new").state.travel_request.origin == "Mumbai"


def test_stored_state_matches_what_was_returned(db, turn):
    r = ready_session(turn, db)
    assert stored(db).state == r.state and stored(db).version == r.version == 1
    assert isinstance(r.state.travel_request, TravelRequest)
