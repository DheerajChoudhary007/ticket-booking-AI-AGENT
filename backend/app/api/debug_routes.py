"""Diagnostic endpoints, mounted only when APP_ENV=development (see main.py).

POST /api/debug/extract runs the extraction step on a single message, statelessly, so extraction
quality can be inspected over HTTP before the conversational workflow exists (Phase 3+).
"""
from collections.abc import Callable
from datetime import date, datetime, time
from typing import Any

from fastapi import APIRouter, Depends, Path
from fastapi.concurrency import run_in_threadpool
from langchain_core.language_models import BaseChatModel
from pydantic import BaseModel, Field

from app.agent.extraction import extract_travel_info
from app.agent.schemas import Intent
from app.api.deps import get_travel_tools, llm_provider, now_provider
from app.api.schemas import MessageIn
from app.domain.issues import FieldIssue
from app.domain.travel import MAX_PASSENGERS, DepartureTimePreference, TransportMode, TravelClass, TravelRequest
from app.domain.validation import missing_fields
from app.mcp_client import TravelToolClient
from app.mcp_servers.contracts import BookingResponse, OptionResponse, SearchResponse

router = APIRouter(prefix="/api/debug", tags=["debug"])


class ExtractResponse(BaseModel):
    today: date
    timezone: str
    intent: Intent
    extracted: dict[str, Any]
    issues: list[FieldIssue]
    missing_fields: list[str]  # stateless: relative to this one message only


@router.post("/extract", response_model=ExtractResponse)
async def extract(
    req: MessageIn,
    make_llm: Callable[[], BaseChatModel] = Depends(llm_provider),
    clock: Callable[[], datetime] = Depends(now_provider),
) -> ExtractResponse:
    llm = make_llm()
    now = clock()
    result = await run_in_threadpool(extract_travel_info, llm, req.message, now)
    return ExtractResponse(
        today=now.date(),
        timezone=getattr(now.tzinfo, "key", str(now.tzinfo)),
        intent=result.intent,
        extracted=result.updates.model_dump(mode="json", exclude_defaults=True),
        issues=result.issues,
        missing_fields=missing_fields(result.updates),
    )


# ---------------------------------------------------------------------------------------------------------------
# Read-only views of the travel tools (MCP). There is deliberately NO booking endpoint here: booking is only
# reachable through the confirmed workflow (Phase 5), never as a direct call.
# ---------------------------------------------------------------------------------------------------------------
class ToolSearchRequest(BaseModel):
    origin: str = Field(max_length=80)
    destination: str = Field(max_length=80)
    travel_date: date
    transport_mode: TransportMode
    passenger_count: int = Field(default=1, ge=1, le=MAX_PASSENGERS)
    travel_class: TravelClass | None = None
    departure_time_preference: DepartureTimePreference | None = None
    arrival_deadline: time | None = None
    budget: float | None = Field(default=None, gt=0)


@router.post("/tools/search", response_model=SearchResponse)
def tools_search(req: ToolSearchRequest, tools: TravelToolClient = Depends(get_travel_tools)) -> SearchResponse:
    """Searches through the same routing the workflow will use (the transport mode picks the tool)."""
    return tools.search_for_request(TravelRequest(**req.model_dump()))


@router.get("/tools/trip/{option_id}", response_model=OptionResponse)
def tools_trip(option_id: str = Path(max_length=40, pattern=r"^[A-Z0-9-]+$"), tools: TravelToolClient = Depends(get_travel_tools)) -> OptionResponse:
    return tools.get_trip_details(option_id)


@router.get("/tools/booking/{booking_id}", response_model=BookingResponse)
def tools_booking(booking_id: str = Path(max_length=20, pattern=r"^[A-Za-z0-9]+$"), tools: TravelToolClient = Depends(get_travel_tools)) -> BookingResponse:
    return tools.get_booking_status(booking_id)
