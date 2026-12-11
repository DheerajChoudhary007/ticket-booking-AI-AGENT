"""Verify Phase 6 using real SQLite, the mock MCP provider, and a previously reviewed trip."""
from datetime import UTC

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.agent.state import BookingSummary, ConversationState, WorkflowStatus
from app.api.deps import get_travel_tools, llm_provider
from app.db.database import Database
from app.db.models import BookingRow, SessionRow, TravelRequestRow
from app.db.repository import SessionRepository
from app.domain.travel import TravelRequest
from app.mcp_servers.contracts import PassengerDetail
from tests.conftest import FIXED_NOW, PROVIDER_DAY


@pytest.fixture
def reviewed_trip(tools):
    request = TravelRequest(
        origin="Jaipur", destination="Delhi", travel_date=PROVIDER_DAY,
        transport_mode="train", passenger_count=1, budget=5000,
    )
    option = tools.search_for_request(request).options[0]
    passengers = [PassengerDetail(name="Alex Demo", age=30)]
    return ConversationState(
        session_id="phase6", travel_request=request, missing_fields=[], search_results=[option],
        selected_option=option, passenger_details=passengers,
        booking_summary=BookingSummary(option=option, passengers=passengers, total_fare=option.total_fare),
        workflow_status=WorkflowStatus.AWAITING_CONFIRMATION,
    )


def test_request_records_follow_trip_edits_without_discarding_the_previous_details(db):
    first = ConversationState(session_id="phase6", travel_request=TravelRequest(origin="Jaipur"))
    changed = first.model_copy(update={"travel_request": TravelRequest(origin="Jaipur", destination="Delhi")})
    with db.session() as session:
        repo = SessionRepository(session)
        v1 = repo.save(first, expected_version=None)
        v2 = repo.save(changed, expected_version=v1.version)
        repo.save(changed, expected_version=v2.version)
        records = list(session.scalars(select(TravelRequestRow)))
        assert len(records) == 2
        assert {row.destination for row in records} == {None, "Delhi"}


def test_booking_write_failure_rolls_back_and_can_be_recovered_without_another_booking(
    app, client, fixed_clock, tools, store, reviewed_trip, tmp_path, monkeypatch,
):
    url = f"sqlite:///{tmp_path / 'application.db'}"
    app.state.database = Database(url)
    app.dependency_overrides[get_travel_tools] = lambda: tools

    def fail_if_model_is_requested():
        raise AssertionError("Booking confirmation must run without calling an LLM")

    app.dependency_overrides[llm_provider] = lambda: fail_if_model_is_requested
    with app.state.database.session() as session:
        SessionRepository(session).save(reviewed_trip, expected_version=None)

    original = SessionRepository._save_records

    def fail_booking_write(repo, state):
        original(repo, state)
        if state.booking_confirmation:
            raise OperationalError("INSERT", {}, RuntimeError("storage interrupted"))

    with monkeypatch.context() as patch:
        patch.setattr(SessionRepository, "_save_records", fail_booking_write)
        result = client.post("/api/chat", json={"session_id": "phase6", "message": "Confirm booking"})
    assert result.status_code == 503
    with app.state.database.session() as session:
        assert SessionRepository(session).get("phase6").state.workflow_status is WorkflowStatus.BOOKING_PENDING
        assert session.scalar(select(func.count()).select_from(BookingRow)) == 0

    app.state.database.dispose()
    app.state.database = Database(url)
    result = client.post("/api/chat", json={"session_id": "phase6", "message": "Retry booking"})
    assert result.status_code == 200, result.text
    booking_id = result.json()["booking_confirmation"]["booking_id"]
    assert store.booked_seats(reviewed_trip.selected_option.option_id) == 1
    with app.state.database.session() as session:
        booking = session.get(BookingRow, booking_id)
        assert booking.session_id == "phase6"
        request = session.get(TravelRequestRow, booking.request_id)
        assert request.destination == "Delhi" and request.status == "booked"
        assert SessionRepository(session).get_booking(booking_id).booking_id == booking_id
    app.state.database.dispose()

    def unavailable(*args, **kwargs):
        pytest.fail("Locally persisted bookings should not need a provider lookup")

    monkeypatch.setattr(tools, "get_booking_status", unavailable)
    assert client.get(f"/api/bookings/{booking_id}").json()["booking_id"] == booking_id
    status = client.post("/api/chat", json={"session_id": "phase6", "message": "Booking status"})
    assert booking_id in status.json()["message"]
    app.state.database.dispose()


def test_legacy_session_and_confirmation_are_projected_on_upgrade(tools, reviewed_trip, tmp_path):
    old_booking = tools.book_ticket(
        session_id="phase6", option_id=reviewed_trip.selected_option.option_id,
        passengers=reviewed_trip.passenger_details, user_confirmed=True,
    ).booking
    state = reviewed_trip.model_copy(update={
        "booking_confirmation": old_booking, "booking_summary": None, "workflow_status": WorkflowStatus.BOOKED,
    })
    url = f"sqlite:///{tmp_path / 'legacy.db'}"
    legacy = create_engine(url)
    SessionRow.__table__.create(legacy)
    with Session(legacy) as session:
        session.add(SessionRow(
            session_id="phase6", workflow_status="booked", state_json=state.model_dump_json(), version=7,
            created_at=FIXED_NOW.astimezone(UTC), updated_at=FIXED_NOW.astimezone(UTC),
        ))
        session.commit()
    legacy.dispose()

    upgraded = Database(url)
    for _ in range(2):
        with upgraded.session() as session:
            repo = SessionRepository(session)
            assert repo.get("phase6").version == 7
            assert repo.get_booking(old_booking.booking_id) == old_booking
            assert session.scalar(select(func.count()).select_from(TravelRequestRow)) == 1
            assert session.scalar(select(func.count()).select_from(BookingRow)) == 1
        upgraded.dispose()


def test_provider_only_booking_remains_retrievable(app, client, tools, reviewed_trip):
    app.dependency_overrides[get_travel_tools] = lambda: tools
    booking = tools.book_ticket(
        session_id="phase6", option_id=reviewed_trip.selected_option.option_id,
        passengers=reviewed_trip.passenger_details, user_confirmed=True,
    ).booking

    response = client.get(f"/api/bookings/{booking.booking_id}")
    assert response.status_code == 200
    assert response.json()["booking_reference"] == booking.booking_reference
