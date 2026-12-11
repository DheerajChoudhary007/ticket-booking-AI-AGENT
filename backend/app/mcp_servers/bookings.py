"""The mock provider's booking store (its own SQLite database, separate from the app's).

Guarantees, even with several server processes sharing one file:
 - Atomic seat check + insert (BEGIN IMMEDIATE), so seats can never be oversold.
 - Idempotency on (session_id, option_id): repeating a booking returns the original instead of booking twice.
"""
import secrets
import sqlite3
import threading
import uuid
from datetime import datetime

from app.mcp_servers.contracts import Booking, BookingStatus, PassengerDetail
from app.mcp_servers.inventory import Offer

_REF_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I


class SeatsUnavailable(Exception):
    def __init__(self, available: int):
        super().__init__(f"only {available} seat(s) left")
        self.available = available


class ServiceDeparted(Exception):
    pass


class BookingStore:
    def __init__(self, path: str = ":memory:"):
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
        self._lock = threading.Lock()  # tool functions run in worker threads
        if path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS bookings (
                   booking_id TEXT PRIMARY KEY,
                   session_id TEXT NOT NULL,
                   option_id TEXT NOT NULL,
                   passenger_count INTEGER NOT NULL,
                   booking_json TEXT NOT NULL,
                   UNIQUE (session_id, option_id)
               )"""
        )
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_bookings_option ON bookings (option_id)")

    def booked_seats(self, option_id: str) -> int:
        with self._lock:
            return self._booked(option_id)

    def _booked(self, option_id: str) -> int:
        return self._conn.execute("SELECT COALESCE(SUM(passenger_count), 0) FROM bookings WHERE option_id = ?", (option_id,)).fetchone()[0]

    def get(self, booking_id: str) -> Booking | None:
        with self._lock:
            row = self._conn.execute("SELECT booking_json FROM bookings WHERE booking_id = ?", (booking_id,)).fetchone()
        return Booking.model_validate_json(row[0]) if row else None

    def _find(self, session_id: str, option_id: str) -> Booking | None:
        row = self._conn.execute("SELECT booking_json FROM bookings WHERE session_id = ? AND option_id = ?", (session_id, option_id)).fetchone()
        return Booking.model_validate_json(row[0]) if row else None

    def book(self, *, session_id: str, offer: Offer, passengers: list[PassengerDetail], now: datetime) -> tuple[Booking, bool]:
        """Returns (booking, duplicate). Raises SeatsUnavailable. `now` should be timezone-aware."""
        option = offer.option
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")  # takes the write lock now, across processes too
            try:
                existing = self._find(session_id, option.option_id)
                if existing is not None:
                    self._conn.execute("COMMIT")
                    return existing, True

                if offer.departure <= now:
                    raise ServiceDeparted

                available = offer.capacity - self._booked(option.option_id)
                if available < len(passengers):
                    self._conn.execute("ROLLBACK")
                    raise SeatsUnavailable(max(available, 0))

                total = round(option.fare_per_passenger * len(passengers), 2)
                booking = Booking(
                    booking_id="BK" + uuid.uuid4().hex[:12].upper(),
                    booking_reference="".join(secrets.choice(_REF_ALPHABET) for _ in range(6)),
                    session_id=session_id, option_id=option.option_id, status=BookingStatus.CONFIRMED,
                    passengers=passengers, fare_per_passenger=option.fare_per_passenger, total_fare=total,
                    created_at=now, option=option.model_copy(update={"total_fare": total}),
                )
                self._conn.execute(
                    "INSERT INTO bookings (booking_id, session_id, option_id, passenger_count, booking_json) VALUES (?, ?, ?, ?, ?)",
                    (booking.booking_id, session_id, option.option_id, len(passengers), booking.model_dump_json()),
                )
                self._conn.execute("COMMIT")
                return booking, False
            except SeatsUnavailable:
                raise
            except BaseException:
                try:
                    self._conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass  # no transaction was open
                raise

    def close(self) -> None:
        with self._lock:
            self._conn.close()
