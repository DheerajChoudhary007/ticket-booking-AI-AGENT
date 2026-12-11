from collections.abc import Callable
from datetime import datetime

from fastapi import APIRouter, Depends, Path
from langchain_core.language_models import BaseChatModel
from sqlalchemy import text

from app.api.deps import get_database, get_travel_tools, llm_provider, now_provider
from app.api.schemas import ChatRequest, ChatResponse, HealthResponse, SessionResponse
from app.config import Settings, get_settings
from app.db.database import Database
from app.db.repository import SessionRepository
from app.errors import BookingNotFoundError, SessionNotFoundError, ToolResponseError
from app.mcp_client import TravelToolClient
from app.mcp_servers.contracts import BOOKING_ID_RE, Booking, ErrorCode
from app.services.conversation_service import ConversationService, TurnResult

router = APIRouter(prefix="/api")


@router.get("/health", response_model=HealthResponse)
def health(settings: Settings = Depends(get_settings), db: Database = Depends(get_database)) -> HealthResponse:
    try:
        with db.session() as session:
            session.execute(text("SELECT 1"))
        database = "ok"
    except Exception:  # health must report, never raise
        database = "error"
    return HealthResponse(
        status="ok" if database == "ok" else "degraded",
        database=database,
        version=settings.app_version,
        environment=settings.app_env,
        llm_provider=settings.llm_provider,
        llm_configured=settings.llm_configured,
    )


def _chat_response(result: TurnResult) -> ChatResponse:
    state = result.state
    request = state.travel_request.model_dump(mode="json", exclude_defaults=True)
    return ChatResponse(
        session_id=state.session_id,
        message=result.message,
        workflow_status=state.workflow_status.value,
        travel_request=request or None,
        missing_fields=state.missing_fields,
        results=state.search_results or None,
        selected_option=state.selected_option,
        booking_summary=state.booking_summary,
        booking_confirmation=state.booking_confirmation,
    )


@router.post("/chat", response_model=ChatResponse, response_model_exclude_none=True)
def chat(
    req: ChatRequest,
    make_llm: Callable[[], BaseChatModel] = Depends(llm_provider),
    clock: Callable[[], datetime] = Depends(now_provider),
    db: Database = Depends(get_database),
    tools: TravelToolClient = Depends(get_travel_tools),
) -> ChatResponse:
    """Blocking work (LLM + database), so this is a plain `def`: FastAPI runs it in a worker thread."""
    session_id = req.resolved_session_id()
    with db.session() as session:
        result = ConversationService(make_llm, SessionRepository(session), clock, tools).handle_message(session_id, req.message)
    return _chat_response(result)


@router.get("/bookings/{booking_id}", response_model=Booking, response_model_exclude_none=True)
def get_booking(
    booking_id: str = Path(pattern=BOOKING_ID_RE.pattern),
    db: Database = Depends(get_database),
    tools: TravelToolClient = Depends(get_travel_tools),
) -> Booking:
    with db.session() as session:
        booking = SessionRepository(session).get_booking(booking_id)
    if booking is not None:
        return booking
    response = tools.get_booking_status(booking_id)
    if response.error and response.error.code is ErrorCode.BOOKING_NOT_FOUND:
        raise BookingNotFoundError("No booking with that ID.")
    if not response.ok or response.booking is None or response.booking.booking_id != booking_id:
        raise ToolResponseError("The travel tool server could not verify that booking.")
    return response.booking


@router.get("/session/{session_id}", response_model=SessionResponse)
def get_session(
    session_id: str = Path(max_length=64, pattern=r"^[A-Za-z0-9_-]+$"),
    db: Database = Depends(get_database),
) -> SessionResponse:
    with db.session() as session:
        stored = SessionRepository(session).get(session_id)
    if stored is None:
        raise SessionNotFoundError(f"No session with id '{session_id}'.")
    return SessionResponse(
        session_id=session_id,
        created_at=stored.created_at,
        updated_at=stored.updated_at,
        workflow_status=stored.state.workflow_status.value,
        state=stored.state,
    )
