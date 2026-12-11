"""Application tables for sessions, travel requests, and confirmed bookings."""
from datetime import date, datetime, time
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Integer, Numeric, String, Text, Time
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class SessionRow(Base):
    __tablename__ = "sessions"

    session_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    workflow_status: Mapped[str] = mapped_column(String(32))
    state_json: Mapped[str] = mapped_column(Text)  # the serialized ConversationState
    version: Mapped[int] = mapped_column(Integer, default=1)  # optimistic-locking counter


class TravelRequestRow(Base):
    __tablename__ = "travel_requests"

    request_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.session_id"), index=True)
    origin: Mapped[str | None] = mapped_column(String(80))
    destination: Mapped[str | None] = mapped_column(String(80))
    travel_date: Mapped[date | None] = mapped_column(Date)
    transport_mode: Mapped[str | None] = mapped_column(String(16))
    passenger_count: Mapped[int | None] = mapped_column(Integer)
    travel_class: Mapped[str | None] = mapped_column(String(32))
    budget: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    arrival_deadline: Mapped[time | None] = mapped_column(Time)
    status: Mapped[str] = mapped_column(String(32))
    request_json: Mapped[str] = mapped_column(Text)


class BookingRow(Base):
    __tablename__ = "bookings"

    booking_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.session_id"), index=True)
    request_id: Mapped[str] = mapped_column(ForeignKey("travel_requests.request_id"), index=True)
    option_id: Mapped[str] = mapped_column(String(40))
    booking_reference: Mapped[str] = mapped_column(String(6))
    total_fare: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    booking_json: Mapped[str] = mapped_column(Text)
