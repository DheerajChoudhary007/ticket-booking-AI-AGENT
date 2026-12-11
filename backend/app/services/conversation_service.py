"""Load the last checkpoint, run one graph turn, and persist its outcome."""
from collections.abc import Callable
from datetime import datetime

from langchain_core.language_models import BaseChatModel
from pydantic import BaseModel

from app.agent.state import ConversationState
from app.agent.workflow import TurnContext, workflow
from app.db.repository import SessionRepository
from app.mcp_client import TravelToolClient


class TurnResult(BaseModel):
    state: ConversationState
    message: str
    version: int


class ConversationService:
    def __init__(
        self,
        make_llm: Callable[[], BaseChatModel],
        repo: SessionRepository,
        clock: Callable[[], datetime],
        tools: TravelToolClient,
    ):
        self._make_llm = make_llm
        self._repo = repo
        self._clock = clock
        self._tools = tools

    def handle_message(self, session_id: str, message: str) -> TurnResult:
        stored = self._repo.get(session_id)
        state = stored.state if stored else ConversationState(session_id=session_id)
        result = workflow.invoke(
            {"state": state, "message": message, "version": stored.version if stored else None},
            context=TurnContext(self._make_llm, self._tools, self._repo, self._clock()),
        )
        state, version = result["state"], result["version"]
        if stored is None or result.get("save", True):
            state = state.model_copy(update={"user_message": message})
            saved = self._repo.save(state, expected_version=version)
            state, version = saved.state, saved.version
        assert version is not None
        return TurnResult(state=state, message=result["reply"], version=version)
