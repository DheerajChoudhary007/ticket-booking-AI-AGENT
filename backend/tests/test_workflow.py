"""Exercise the chat workflow with a scripted LLM and the real MCP protocol."""
import pytest

from app.agent.schemas import Intent, TravelExtraction as Ex
from app.agent.state import WorkflowStatus
from app.api.deps import get_travel_tools
from app.db.database import Database
from app.db.repository import SessionRepository
from app.errors import ToolTimeoutError, ToolUnavailableError
from tests.conftest import StubLLM

TRIP = dict(origin="Jaipur", destination="Delhi", transport_mode="train", travel_date_text="tomorrow", passenger_count=2)


@pytest.fixture
def send(app, client, fixed_clock, tools):
    app.dependency_overrides[get_travel_tools] = lambda: tools

    def chat(message, sid="phase5", expected=200):
        response = client.post("/api/chat", json={"session_id": sid, "message": message})
        assert response.status_code == expected, response.text
        return response.json()

    return chat


def review(send, use_llm):
    use_llm(StubLLM(structured=[Ex(**TRIP)]))
    results = send("Train from Jaipur to Delhi tomorrow for two")["results"]
    option = results[0]
    assert send(f"select {option['option_id']}")["workflow_status"] == "collecting_passengers"
    body = send("Alex Demo, 30; Casey Demo aged 27")
    assert body["workflow_status"] == "awaiting_confirmation"
    return option, body


def test_full_flow_with_ranked_results_and_multiple_passenger_turns(send, use_llm, client, store):
    use_llm(StubLLM(structured=[Ex(origin="Jaipur", destination="Delhi"), Ex(
        transport_mode="train", travel_date_text="tomorrow", passenger_count=2,
    )]))
    assert send("Jaipur to Delhi")["workflow_status"] == "collecting_info"
    blocked = send("confirm booking")
    assert "booking_confirmation" not in blocked
    body = send("train tomorrow for two")
    results = body["results"]
    fares = [o["fare_per_passenger"] for o in results]
    assert fares == sorted(fares)
    chosen = results[0]
    assert "valid number" in send("option 999")["message"]
    assert send("I'll take the first")["selected_option"]["option_id"] == chosen["option_id"]
    assert "age from 0 to 120" in send("Alex Demo, 121")["message"]
    assert send("Alex Demo, 30")["workflow_status"] == "collecting_passengers"
    ready = send("Casey Demo, 27")
    assert ready["booking_summary"]["total_fare"] == chosen["total_fare"]
    assert store.booked_seats(chosen["option_id"]) == 0

    confirmed = send("Confirm booking")
    booking = confirmed["booking_confirmation"]
    assert confirmed["workflow_status"] == "booked"
    assert [p["name"] for p in booking["passengers"]] == ["Alex Demo", "Casey Demo"]
    assert send("Confirm booking")["booking_confirmation"] == booking
    assert store.booked_seats(chosen["option_id"]) == 2
    assert client.get(f"/api/bookings/{booking['booking_id']}").json() == booking
    assert booking["booking_reference"] in send("Booking status")["message"]
    assert "couldn’t find" in send(f"Booking status {booking['booking_id']}", sid="another")["message"]
    assert client.get("/api/bookings/BK000000000000").status_code == 404
    assert client.get("/api/bookings/bad-id").status_code == 422


@pytest.mark.parametrize(("mode", "origin"), [("train", "Jaipur"), ("bus", "Jaipur"), ("flight", "Mumbai")])
def test_each_transport_mode_searches_the_provider(send, use_llm, mode, origin):
    use_llm(StubLLM(structured=[Ex(**{**TRIP, "transport_mode": mode, "origin": origin})]))
    options = send(f"{mode} {origin} to Delhi tomorrow for two")["results"]
    assert options and {o["mode"] for o in options} == {mode}


def test_llm_intent_cannot_authorize_booking_and_decline_clears_review(send, use_llm, store):
    chosen, _ = review(send, use_llm)
    use_llm(StubLLM(structured=[Ex(intent=Intent.CONFIRM_BOOKING)]))
    result = send("Do not confirm booking!")
    assert result["workflow_status"] == "awaiting_confirmation"
    assert store.booked_seats(chosen["option_id"]) == 0
    declined = send("Decline booking")
    assert declined["workflow_status"] == "awaiting_selection"
    assert "booking_summary" not in declined
    assert "booking_confirmation" not in send("Confirm booking")


def test_correction_invalidates_the_old_review(send, use_llm, store):
    chosen, _ = review(send, use_llm)
    use_llm(StubLLM(structured=[Ex(intent=Intent.UPDATE_TRAVEL_REQUEST, travel_date_text="day after tomorrow")]))
    result = send("Actually make it the day after tomorrow")
    assert result["workflow_status"] == "awaiting_selection"
    assert "booking_summary" not in result
    assert all(o["option_id"] != chosen["option_id"] for o in result["results"])
    assert "booking_confirmation" not in send("Confirm booking")
    assert store.booked_seats(chosen["option_id"]) == 0


def test_tool_failure_keeps_request_and_search_can_be_retried(send, use_llm, tools, monkeypatch):
    use_llm(StubLLM(structured=[Ex(**TRIP)]))
    with monkeypatch.context() as patch:
        def unavailable(_):
            raise ToolUnavailableError("internal detail")

        patch.setattr(tools, "search_for_request", unavailable)
        failed = send("Train from Jaipur to Delhi tomorrow for two")
    assert failed["workflow_status"] == "search_failed"
    assert "internal detail" not in failed["message"]
    resumed = send("Search again")
    assert resumed["travel_request"] == failed["travel_request"]
    assert resumed["results"]


def test_empty_search_and_location_ambiguity_allow_corrections(send, use_llm):
    use_llm(StubLLM(structured=[Ex(**{**TRIP, "destination": "Aurangabad", "budget": 1}), Ex(destination="Delhi")]))
    ambiguous = send("Train to Aurangabad")
    assert ambiguous["workflow_status"] == "search_failed"
    assert "results" not in ambiguous
    assert "Aurangabad (Bihar)" in ambiguous["message"]
    empty = send("I meant Delhi")
    assert empty["workflow_status"] == "no_results"
    assert "No options match" in empty["message"]


def test_booking_timeout_recovers_same_booking_after_session_database_reopens(
    send, use_llm, tools, store, app, tmp_path, monkeypatch,
):
    app.state.database = Database(f"sqlite:///{tmp_path / 'sessions.db'}")
    option, _ = review(send, use_llm)
    original = tools.book_ticket

    def completed_but_lost(**kwargs):
        booking = original(**kwargs).booking
        assert booking is not None
        raise ToolTimeoutError("response lost")

    with monkeypatch.context() as patch:
        patch.setattr(tools, "book_ticket", completed_but_lost)
        pending = send("Confirm booking")
    assert pending["workflow_status"] == "booking_pending"
    assert "booking_confirmation" not in pending
    app.state.database.dispose()
    recovered = send("Retry booking")
    assert recovered["workflow_status"] == "booked"
    assert "existing booking" in recovered["message"]
    assert store.booked_seats(option["option_id"]) == 2
    app.state.database.dispose()


def test_stale_review_conflict_cannot_reach_the_booking_tool(send, use_llm, app, store, monkeypatch, tmp_path):
    app.state.database = Database(f"sqlite:///{tmp_path / 'sessions.db'}")
    option, _ = review(send, use_llm)
    save = SessionRepository.save

    def correct_before_claim(repository, state, *, expected_version):
        if state.workflow_status is WorkflowStatus.BOOKING_PENDING:
            with app.state.database.session() as session:
                other = SessionRepository(session)
                current = other.get(state.session_id)
                changed = current.state.model_copy(update={
                    "workflow_status": WorkflowStatus.AWAITING_SELECTION, "booking_summary": None,
                })
                save(other, changed, expected_version=current.version)
        return save(repository, state, expected_version=expected_version)

    monkeypatch.setattr(SessionRepository, "save", correct_before_claim)
    assert send("Confirm booking", expected=409)["error"] == "session_conflict"
    assert store.booked_seats(option["option_id"]) == 0
    app.state.database.dispose()
