"""Session persistence. All database access for conversation state lives here, away from agent logic.

Concurrency: every write is guarded by a version number (optimistic locking). If two requests for the
same session overlap, the second write is rejected with SessionConflictError instead of silently
overwriting the first one.
"""
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256

from pydantic import ValidationError
from sqlalchemy import exists, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.agent.state import ConversationState
from app.db.models import BookingRow, SessionRow, TravelRequestRow
from app.errors import DatabaseError, SessionConflictError
from app.mcp_servers.contracts import Booking

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StoredSession:
    state: ConversationState
    version: int
    created_at: datetime
    updated_at: datetime


def _aware(dt: datetime) -> datetime:
    # SQLite returns naive datetimes; everything we store is UTC.
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _to_stored(row: SessionRow) -> StoredSession:
    try:
        state = ConversationState.model_validate_json(row.state_json)
    except ValidationError as exc:
        raise DatabaseError("The stored state for this session is unreadable.") from exc
    return StoredSession(state, row.version, _aware(row.created_at), _aware(row.updated_at))


class SessionRepository:
    def __init__(self, db: Session):
        self._db = db

    def get(self, session_id: str) -> StoredSession | None:
        try:
            row = self._db.get(SessionRow, session_id)
        except SQLAlchemyError as exc:
            raise DatabaseError("The database request failed. Please try again.") from exc
        return _to_stored(row) if row else None

    def get_booking(self, booking_id: str) -> Booking | None:
        try:
            row = self._db.get(BookingRow, booking_id)
            return Booking.model_validate_json(row.booking_json) if row else None
        except (SQLAlchemyError, ValidationError) as exc:
            raise DatabaseError("The stored booking could not be read.") from exc

    def backfill(self) -> None:
        """Project the last checkpoint for sessions created before the Phase 6 tables existed."""
        snapshots = self._db.scalars(select(SessionRow).where(
            ~exists().where(TravelRequestRow.session_id == SessionRow.session_id),
        ))
        for row in snapshots:
            try:
                state = _to_stored(row).state
            except DatabaseError:
                logger.warning("Skipping an unreadable legacy session during database backfill.")
                continue
            self._save_records(state)
        self._db.commit()

    def _save_records(self, state: ConversationState) -> None:
        request = state.travel_request
        values = request.model_dump(mode="json", exclude_defaults=True)
        if not values:
            return
        request_json = json.dumps(values, sort_keys=True, ensure_ascii=False)
        request_id = sha256(f"{state.session_id}:{request_json}".encode()).hexdigest()
        request_row = self._db.get(TravelRequestRow, request_id)
        if request_row is None:
            request_row = TravelRequestRow(
                request_id=request_id, session_id=state.session_id, origin=request.origin,
                destination=request.destination, travel_date=request.travel_date,
                transport_mode=request.transport_mode, passenger_count=request.passenger_count,
                travel_class=request.travel_class, budget=request.budget, arrival_deadline=request.arrival_deadline,
                request_json=request_json,
            )
            self._db.add(request_row)
        request_row.status = state.workflow_status.value

        booking = state.booking_confirmation
        if booking is None or self._db.get(BookingRow, booking.booking_id) is not None:
            return
        if booking.session_id != state.session_id:
            raise DatabaseError("The booking belongs to a different session.")
        self._db.flush()
        self._db.add(BookingRow(
            booking_id=booking.booking_id, session_id=state.session_id, request_id=request_id,
            option_id=booking.option_id, booking_reference=booking.booking_reference,
            total_fare=booking.total_fare, status=booking.status.value,
            created_at=booking.created_at.astimezone(UTC), booking_json=booking.model_dump_json(),
        ))

    def save(self, state: ConversationState, *, expected_version: int | None) -> StoredSession:
        """Insert a new session (expected_version=None) or update an existing one.

        Raises SessionConflictError if the session was created/changed by someone else in the meantime."""
        now = datetime.now(UTC)
        try:
            if expected_version is None:
                row = SessionRow(
                    session_id=state.session_id,
                    created_at=now,
                    updated_at=now,
                    workflow_status=state.workflow_status.value,
                    state_json=state.model_dump_json(),
                    version=1,
                )
                self._db.add(row)
                self._db.flush()
                self._save_records(state)
                self._db.commit()
                return _to_stored(row)

            result = self._db.execute(
                update(SessionRow)
                .where(SessionRow.session_id == state.session_id, SessionRow.version == expected_version)
                .values(
                    state_json=state.model_dump_json(),
                    workflow_status=state.workflow_status.value,
                    updated_at=now,
                    version=expected_version + 1,
                )
            )
            if result.rowcount != 1:
                self._db.rollback()
                raise SessionConflictError("This session was changed by another request. Please send your message again.")
            # Read while the write transaction still owns the row, so a later turn cannot change this result.
            row = self._db.get(SessionRow, state.session_id, populate_existing=True)
            assert row is not None
            stored = _to_stored(row)
            self._save_records(stored.state)
            self._db.commit()
            return stored
        except IntegrityError as exc:  # someone created this session id first
            self._db.rollback()
            raise SessionConflictError("This session was changed by another request. Please send your message again.") from exc
        except SQLAlchemyError as exc:
            self._db.rollback()
            raise DatabaseError("The database request failed. Please try again.") from exc
        except DatabaseError:
            self._db.rollback()
            raise
