"""The tool contract shared by the travel MCP server and our client.

Any provider (the mock now, a real adapter later) must answer the six tools with these shapes. The client
re-validates every response against these models, because tool output is UNTRUSTED data:
 - text fields are stripped of control/format characters and truncated, so a provider cannot smuggle terminal
   escapes, invisible text or oversized blobs into our system;
 - structural rules (ok <=> no error, id formats, numeric ranges) are enforced;
 - nothing from a response is ever treated as an instruction. It is only displayed or compared.
"""
import re
import unicodedata
from datetime import date, datetime, time
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.domain.travel import MAX_PASSENGERS, TransportMode, TravelClass

OPTION_ID_RE = re.compile(r"^(TRN|FLT|BUS)-([A-Z]{3})-([A-Z]{3})-(\d{8})-(\d{2})-([A-Z0-9]{2})$")
BOOKING_ID_RE = re.compile(r"^BK[0-9A-F]{12}$")
BOOKING_REFERENCE_RE = re.compile(r"^[A-Z0-9]{6}$")
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def clean_text(value: str, max_length: int) -> str:
    """Replace control/format/private-use characters (newlines, ANSI escapes, zero-width and bidi-override
    characters...) with spaces, collapse whitespace, truncate."""
    spaced = "".join(" " if unicodedata.category(ch).startswith("C") else ch for ch in value)
    return " ".join(spaced.split())[:max_length]


def _cleaner(max_length: int):
    return AfterValidator(lambda v: clean_text(v, max_length))


ShortText = Annotated[str, _cleaner(80)]
MessageText = Annotated[str, _cleaner(300)]


class ErrorCode(StrEnum):
    INVALID_INPUT = "invalid_input"
    UNKNOWN_LOCATION = "unknown_location"
    AMBIGUOUS_LOCATION = "ambiguous_location"
    OPTION_NOT_FOUND = "option_not_found"
    NOT_CONFIRMED = "not_confirmed"
    INSUFFICIENT_SEATS = "insufficient_seats"
    BOOKING_NOT_FOUND = "booking_not_found"


class ToolError(BaseModel):
    code: ErrorCode
    message: MessageText
    candidates: list[ShortText] = Field(default_factory=list, max_length=10)  # e.g. places the user may have meant


class TravelOption(BaseModel):
    """One bookable product: a specific service in a specific class on a specific date."""

    model_config = ConfigDict(extra="ignore")

    option_id: str
    mode: TransportMode
    operator: ShortText
    service_name: ShortText
    service_number: ShortText
    origin: ShortText
    destination: ShortText
    travel_date: date
    departure_time: time
    arrival_time: time
    arrival_day_offset: int = Field(ge=0, le=3)  # 1 = arrives the next day
    duration_minutes: int = Field(gt=0, le=72 * 60)
    travel_class: TravelClass
    fare_per_passenger: float = Field(gt=0, le=1_000_000)
    total_fare: float | None = Field(default=None, gt=0)  # fare_per_passenger x passengers, set on search/booking
    currency: Literal["INR"] = "INR"
    seats_available: int = Field(ge=0, le=10_000)
    is_mock: bool = True

    @field_validator("option_id")
    @classmethod
    def _option_id_format(cls, v: str) -> str:
        if not OPTION_ID_RE.fullmatch(v):
            raise ValueError("malformed option_id")
        return v


def _is_name_char(ch: str) -> bool:
    return unicodedata.category(ch)[0] in {"L", "M"} or ch in " .'-"


class PassengerDetail(BaseModel):
    """Deliberately minimal. This prototype uses mock passenger data and must not collect real identity details."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=60)
    age: int = Field(ge=0, le=120)
    gender: Literal["male", "female", "other"] | None = None

    @field_validator("name")
    @classmethod
    def _clean_name(cls, v: str) -> str:
        cleaned = " ".join(v.split())
        if not cleaned or not any(unicodedata.category(c)[0] == "L" for c in cleaned) or not all(map(_is_name_char, cleaned)):
            raise ValueError("name must contain letters and only basic punctuation")
        return cleaned


class BookingStatus(StrEnum):
    CONFIRMED = "confirmed"


class Booking(BaseModel):
    model_config = ConfigDict(extra="ignore")

    booking_id: str
    booking_reference: str
    session_id: str
    option_id: str
    status: BookingStatus
    passengers: list[PassengerDetail] = Field(min_length=1, max_length=MAX_PASSENGERS)
    fare_per_passenger: float = Field(gt=0)
    total_fare: float = Field(gt=0)
    currency: Literal["INR"] = "INR"
    created_at: datetime
    option: TravelOption

    @field_validator("booking_id")
    @classmethod
    def _booking_id_format(cls, v: str) -> str:
        if not BOOKING_ID_RE.fullmatch(v):
            raise ValueError("malformed booking_id")
        return v

    @field_validator("booking_reference")
    @classmethod
    def _reference_format(cls, v: str) -> str:
        if not BOOKING_REFERENCE_RE.fullmatch(v):
            raise ValueError("malformed booking_reference")
        return v

    @field_validator("session_id")
    @classmethod
    def _session_format(cls, v: str) -> str:
        if not SESSION_ID_RE.fullmatch(v):
            raise ValueError("malformed session_id")
        return v


class _Response(BaseModel):
    """`ok` must agree with `error`, otherwise the response is rejected as untrustworthy."""

    model_config = ConfigDict(extra="ignore")

    ok: bool
    error: ToolError | None = None

    @model_validator(mode="after")
    def _ok_matches_error(self):
        if self.ok == (self.error is not None):
            raise ValueError("`ok` and `error` disagree")
        return self


class SearchResponse(_Response):
    options: list[TravelOption] = Field(default_factory=list, max_length=100)
    unfiltered_count: int = Field(default=0, ge=0, le=10_000)  # services on this route/date before preference filters
    resolved_origin: ShortText | None = None  # canonical names the provider matched
    resolved_destination: ShortText | None = None

    @classmethod
    def failure(cls, code: ErrorCode, message: str, candidates: list[str] | tuple[str, ...] = ()) -> "SearchResponse":
        return cls(ok=False, error=ToolError(code=code, message=message, candidates=list(candidates)))


class OptionResponse(_Response):
    option: TravelOption | None = None

    @classmethod
    def failure(cls, code: ErrorCode, message: str) -> "OptionResponse":
        return cls(ok=False, error=ToolError(code=code, message=message))

    @model_validator(mode="after")
    def _option_present_when_ok(self):
        if self.ok and self.option is None:
            raise ValueError("ok response without an option")
        return self


class BookingResponse(_Response):
    booking: Booking | None = None
    duplicate: bool = False  # True if this (session, option) was already booked; the original booking is returned

    @classmethod
    def failure(cls, code: ErrorCode, message: str) -> "BookingResponse":
        return cls(ok=False, error=ToolError(code=code, message=message))

    @model_validator(mode="after")
    def _booking_present_when_ok(self):
        if self.ok and self.booking is None:
            raise ValueError("ok response without a booking")
        return self
