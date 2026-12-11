from datetime import UTC, datetime

import pytest
from sqlalchemy.exc import OperationalError

from app.agent.schemas import Intent
from app.agent.state import ConversationState, WorkflowStatus
from app.db.database import Database
from app.db.models import SessionRow
from app.db.repository import SessionRepository
from app.domain.issues import FieldIssue, IssueCode
from app.domain.travel import TravelRequest
from app.domain.validation import MANDATORY_FIELDS
from app.errors import DatabaseError, SessionConflictError


def full_state(sid="s1", **over) -> ConversationState:
    fields = dict(
        session_id=sid,
        user_message="Jaipur to Delhi tomorrow",
        intent=Intent.NEW_TRAVEL_REQUEST,
        travel_request=TravelRequest(origin="Jaipur", destination="Delhi", travel_date="2026-11-22", arrival_deadline="18:00"),
        missing_fields=["transport_mode", "passenger_count"],
        issues=[FieldIssue(field="budget", code=IssueCode.INVALID_VALUE, message="bad")],
        awaiting_fields=["transport_mode"],
        ask_counts={"transport_mode": 2},
    )
    fields.update(over)  # overrides replace the defaults
    return ConversationState(**fields)


# ------------------------------------------------------------------ state model
def test_new_state_has_every_mandatory_field_missing():
    s = ConversationState(session_id="x")
    assert s.missing_fields == list(MANDATORY_FIELDS) and s.workflow_status is WorkflowStatus.COLLECTING_INFO
    assert s.search_results == [] and s.selected_option is None and s.booking_confirmation is None


def test_state_json_roundtrip_preserves_types():
    original = full_state()
    restored = ConversationState.model_validate_json(original.model_dump_json())
    assert restored == original
    assert restored.travel_request.travel_date.isoformat() == "2026-11-22"
    assert restored.travel_request.arrival_deadline.hour == 18


def test_unknown_keys_in_stored_json_are_ignored():
    raw = ConversationState(session_id="x").model_dump()
    raw["field_from_a_future_version"] = 1
    assert ConversationState.model_validate(raw).session_id == "x"


def test_missing_new_keys_in_old_stored_json_get_defaults():
    assert ConversationState.model_validate({"session_id": "old"}).ask_counts == {}


# ------------------------------------------------------------------ repository
def test_save_then_get_roundtrip(db):
    with db.session() as s:
        repo = SessionRepository(s)
        saved = repo.save(full_state(), expected_version=None)
        got = repo.get("s1")
    assert got.state == full_state() and got.version == 1 == saved.version
    assert got.created_at.tzinfo is not None and got.updated_at.tzinfo is not None


def test_get_unknown_session_returns_none(db):
    with db.session() as s:
        assert SessionRepository(s).get("nope") is None


def test_update_bumps_version_and_timestamp(db):
    with db.session() as s:
        repo = SessionRepository(s)
        first = repo.save(full_state(), expected_version=None)
        second = repo.save(full_state(user_message="changed"), expected_version=first.version)
    assert second.version == 2 and second.state.user_message == "changed"
    assert second.created_at == first.created_at and second.updated_at >= first.updated_at


def test_stale_version_is_rejected_and_nothing_is_overwritten(db):
    with db.session() as s:
        repo = SessionRepository(s)
        v1 = repo.save(full_state(), expected_version=None)
        repo.save(full_state(user_message="winner"), expected_version=v1.version)  # -> version 2
        with pytest.raises(SessionConflictError):
            repo.save(full_state(user_message="loser"), expected_version=v1.version)  # still based on version 1
        assert repo.get("s1").state.user_message == "winner" and repo.get("s1").version == 2


def test_creating_an_existing_session_conflicts(db):
    with db.session() as s:
        repo = SessionRepository(s)
        repo.save(full_state(), expected_version=None)
        with pytest.raises(SessionConflictError):
            repo.save(full_state(), expected_version=None)
        assert repo.get("s1") is not None  # the session is still usable after the failed insert


def test_workflow_status_column_tracks_state(db):
    with db.session() as s:
        SessionRepository(s).save(full_state(workflow_status=WorkflowStatus.READY_TO_SEARCH), expected_version=None)
        assert s.get(SessionRow, "s1").workflow_status == "ready_to_search"


def test_unreadable_stored_state_is_reported_not_crashed(db):
    with db.session() as s:
        now = datetime.now(UTC)
        s.add(SessionRow(session_id="bad", created_at=now, updated_at=now, workflow_status="x", state_json="{not json", version=1))
        s.commit()
        with pytest.raises(DatabaseError):
            SessionRepository(s).get("bad")


def test_database_failures_are_wrapped_and_rolled_back(db, monkeypatch):
    with db.session() as s:
        repo = SessionRepository(s)
        v1 = repo.save(full_state(), expected_version=None)

        def boom(*a, **k):
            raise OperationalError("UPDATE", {}, Exception("disk I/O error"))

        monkeypatch.setattr(s, "execute", boom)
        with pytest.raises(DatabaseError) as e:
            repo.save(full_state(user_message="x"), expected_version=v1.version)
        assert "disk I/O error" not in e.value.message  # internals are not leaked to clients
        monkeypatch.undo()
        assert repo.get("s1").state.user_message == "Jaipur to Delhi tomorrow"


# ------------------------------------------------------------------ database handle
def test_session_survives_a_full_restart(tmp_path):
    """Persistence across process restarts: new Database object, new connections, same file."""
    url = f"sqlite:///{tmp_path / 'trip.db'}"
    first = Database(url)
    with first.session() as s:
        SessionRepository(s).save(full_state(), expected_version=None)
    first.dispose()

    second = Database(url)  # simulates the server being restarted
    with second.session() as s:
        got = SessionRepository(s).get("s1")
    second.dispose()
    assert got is not None and got.state.travel_request.destination == "Delhi" and got.state.ask_counts == {"transport_mode": 2}


def test_database_is_created_lazily(tmp_path):
    path = tmp_path / "lazy.db"
    database = Database(f"sqlite:///{path}")
    assert not path.exists()  # constructing the handle (e.g. importing the app) touches nothing
    with database.session():
        pass
    assert path.exists()
    database.dispose()


def test_unusable_database_path_raises_a_clean_error(tmp_path):
    with pytest.raises(DatabaseError):
        Database(f"sqlite:///{tmp_path}/missing_dir/x.db").session()
