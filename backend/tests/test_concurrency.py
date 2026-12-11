"""Real concurrency against a real SQLite *file* (the in-memory tests share one connection and can't show this).

Several requests hit the same session at once. Exactly the guarantee we promise is checked: every response is
either a success or a clean 409 (never a 500), at least one succeeds, and the stored version equals the number of
successful writes, i.e. no write was lost or applied twice."""
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.agent.schemas import TravelExtraction as Ex
from app.api.deps import get_database, llm_provider, now_provider
from app.db.database import Database
from app.db.repository import SessionRepository
from app.main import create_app
from tests.conftest import FIXED_NOW, StubLLM

N = 8


@pytest.fixture
def file_app(tmp_path):
    app = create_app()
    database = Database(f"sqlite:///{tmp_path / 'race.db'}")
    app.dependency_overrides[get_database] = lambda: database
    app.dependency_overrides[now_provider] = lambda: (lambda: FIXED_NOW)
    yield app, database
    database.dispose()


def _fire(app, session_id, field_values):
    def one(i):
        # A short pause inside extraction widens the read-modify-write window so requests genuinely overlap.
        stub = StubLLM(structured=Ex(origin=field_values[i]), on_invoke=lambda: time.sleep(0.15))
        app.dependency_overrides[llm_provider] = lambda: (lambda: stub)
        with TestClient(app, raise_server_exceptions=False) as client:
            return client.post("/api/chat", json={"message": "hi", "session_id": session_id}).status_code

    with ThreadPoolExecutor(max_workers=N) as pool:
        return list(pool.map(one, range(N)))


def test_simultaneous_first_messages_for_a_new_session(file_app):
    app, database = file_app
    codes = _fire(app, "race-new", [f"City{chr(65 + i)}" for i in range(N)])
    assert set(codes) <= {200, 409}, codes
    successes = codes.count(200)
    assert successes >= 1
    with database.session() as s:
        stored = SessionRepository(s).get("race-new")
    assert stored.version == successes  # no lost or duplicated writes
    assert stored.state.travel_request.origin is not None


def test_simultaneous_messages_for_an_existing_session(file_app):
    app, database = file_app
    with TestClient(app) as client:
        app.dependency_overrides[llm_provider] = lambda: (lambda: StubLLM(structured=Ex(destination="Delhi")))
        assert client.post("/api/chat", json={"message": "start", "session_id": "race-old"}).status_code == 200

    codes = _fire(app, "race-old", [f"City{chr(65 + i)}" for i in range(N)])
    assert set(codes) <= {200, 409}, codes
    successes = codes.count(200)
    assert successes >= 1
    with database.session() as s:
        stored = SessionRepository(s).get("race-old")
    assert stored.version == 1 + successes
    assert stored.state.travel_request.destination == "Delhi"  # earlier details survive the race
