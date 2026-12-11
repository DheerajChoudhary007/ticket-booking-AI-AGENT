from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from app.api.deps import llm_provider, now_provider
from app.config import Settings, get_settings
from app.domain.dates import get_now
from app.main import create_app

# Saturday 21 Nov 2026, 10:00 in Asia/Kolkata. Fixed so date assertions are deterministic.
FIXED_NOW = get_now("Asia/Kolkata", datetime(2026, 11, 21, 4, 30, tzinfo=UTC))


class _StructuredRunnable:
    def __init__(self, outer: "StubLLM"):
        self.outer = outer

    def invoke(self, messages):
        self.outer.calls.append(messages)
        if self.outer.on_invoke:
            self.outer.on_invoke()
        if self.outer.exc:
            raise self.outer.exc
        structured = self.outer.structured
        if isinstance(structured, list):  # one entry per turn, consumed in order
            assert structured, "StubLLM ran out of scripted extractions"
            return structured.pop(0)
        return structured


class StubLLM:
    """Stand-in for a chat model. .invoke serves plain chat; .with_structured_output serves extraction."""

    def __init__(self, reply="Hello! Where would you like to travel?", exc: Exception | None = None, structured=None, on_invoke=None):
        self.reply, self.exc, self.structured, self.on_invoke, self.calls = reply, exc, structured, on_invoke, []

    def invoke(self, messages):
        self.calls.append(messages)
        if self.exc:
            raise self.exc
        return AIMessage(content=self.reply)

    def with_structured_output(self, schema, **kwargs):
        self.schema = schema
        return _StructuredRunnable(self)


@pytest.fixture(autouse=True)
def clean_env(request, monkeypatch):
    """Isolate tests from the developer's real environment AND their .env file.

    Env vars outrank .env in pydantic-settings, so we pin them rather than merely deleting them.
    Tests marked `live` deliberately use the real configuration."""
    if request.node.get_closest_marker("live"):
        yield
        return
    # Never read the developer's .env: pinning individual variables misses any we forgot (it did, once).
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("LLM_PROVIDER", "google_genai")
    monkeypatch.setenv("LLM_MODEL", "gemini-3.6-flash")
    monkeypatch.setenv("DATABASE_URL", "sqlite://")  # in-memory: tests must never create a database file
    monkeypatch.setenv("MOCK_PROVIDER_DB", ":memory:")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("APP_TIMEZONE", "Asia/Kolkata")
    monkeypatch.delenv("LLM_TEMPERATURE", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def app():
    return create_app()


@pytest.fixture
def client(app):
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def use_llm(app):
    def _use(stub: StubLLM) -> StubLLM:
        app.dependency_overrides[llm_provider] = lambda: (lambda: stub)
        return stub

    return _use


@pytest.fixture
def fixed_clock(app):
    app.dependency_overrides[now_provider] = lambda: (lambda: FIXED_NOW)
    return FIXED_NOW


@pytest.fixture
def db():
    from app.db.database import Database

    database = Database("sqlite://")
    yield database
    database.dispose()


# ---------------------------------------------------------------------------------------------- mock provider
from datetime import timedelta  # noqa: E402

PROVIDER_DAY = FIXED_NOW.date() + timedelta(days=3)  # Tue 24 Nov 2026: a normal future date for searches


@pytest.fixture
def store():
    from app.mcp_servers.bookings import BookingStore

    s = BookingStore()
    yield s
    s.close()


@pytest.fixture
def inventory(store):
    from app.mcp_servers.inventory import MockInventory

    return MockInventory(store.booked_seats, lambda: FIXED_NOW)


@pytest.fixture
def tools(store):
    """The real client talking to the real MCP server over the MCP protocol, in-process, with a fixed clock."""
    from app.mcp_client import TravelToolClient
    from app.mcp_servers.travel_server import create_server

    client = TravelToolClient(create_server(store=store, now_fn=lambda: FIXED_NOW))
    yield client
    client.close()
