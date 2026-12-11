"""The persistent conversation state used to resume the workflow on the next chat turn."""
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from app.agent.schemas import Intent
from app.domain.issues import FieldIssue
from app.domain.travel import TravelRequest
from app.domain.validation import MANDATORY_FIELDS
from app.mcp_servers.contracts import Booking, PassengerDetail, TravelOption


class WorkflowStatus(StrEnum):
    COLLECTING_INFO = "collecting_info"  # something mandatory is missing or invalid
    READY_TO_SEARCH = "ready_to_search"
    SEARCH_FAILED = "search_failed"
    NO_RESULTS = "no_results"
    AWAITING_SELECTION = "awaiting_selection"
    COLLECTING_PASSENGERS = "collecting_passengers"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    BOOKING_PENDING = "booking_pending"
    BOOKED = "booked"


class BookingSummary(BaseModel):
    option: TravelOption
    passengers: list[PassengerDetail]
    total_fare: float


class ConversationState(BaseModel):
    model_config = ConfigDict(extra="ignore")

    session_id: str
    user_message: str | None = None  # latest message
    intent: Intent | None = None  # latest suggested intent
    travel_request: TravelRequest = Field(default_factory=TravelRequest)
    missing_fields: list[str] = Field(default_factory=lambda: list(MANDATORY_FIELDS))
    issues: list[FieldIssue] = Field(default_factory=list)  # outstanding problems from the latest turn

    # Clarification bookkeeping: what we just asked, and how often (to avoid repeating ourselves).
    awaiting_fields: list[str] = Field(default_factory=list)
    ask_counts: dict[str, int] = Field(default_factory=dict)

    search_results: list[TravelOption] = Field(default_factory=list)
    selected_option: TravelOption | None = None
    passenger_details: list[PassengerDetail] = Field(default_factory=list)
    booking_summary: BookingSummary | None = None
    booking_confirmation: Booking | None = None

    workflow_status: WorkflowStatus = WorkflowStatus.COLLECTING_INFO
    error_message: str | None = None
