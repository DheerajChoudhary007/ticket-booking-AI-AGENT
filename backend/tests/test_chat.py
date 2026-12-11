import pytest

from app.agent.schemas import TravelExtraction as Ex
from app.api.deps import get_database, get_travel_tools
from app.db.database import Database
from app.db.repository import SessionRepository
from tests.conftest import StubLLM

ASK_MODE = "Would you like to travel by train, bus or flight?"


def chat(client, message="hi", **extra):
    return client.post("/api/chat", json={"message": message, **extra})


# ------------------------------------------------------------------ the conversation over HTTP
def test_first_message_creates_a_session_and_asks_the_next_question(client, use_llm, fixed_clock):
    use_llm(StubLLM(structured=[Ex(intent="new_travel_request", origin="Jaipur", destination="Delhi")]))
    r = chat(client, "Jaipur to Delhi")
    assert r.status_code == 200
    body = r.json()
    assert len(body["session_id"]) == 32
    assert body["message"] == f"So far: Jaipur → Delhi. {ASK_MODE}"
    assert body["workflow_status"] == "collecting_info"
    assert body["travel_request"] == {"origin": "Jaipur", "destination": "Delhi"}
    assert body["missing_fields"] == ["transport_mode", "travel_date", "passenger_count"]
    assert not {"results", "selected_option", "booking_summary", "booking_confirmation"} & body.keys()


def test_conversation_continues_and_completes_with_the_same_session_id(app, client, use_llm, fixed_clock, tools):
    app.dependency_overrides[get_travel_tools] = lambda: tools
    use_llm(
        StubLLM(
            structured=[
                Ex(origin="Jaipur", destination="Delhi"),
                Ex(transport_mode="train", travel_date_text="tomorrow", passenger_count=2),
            ]
        )
    )
    sid = chat(client, "Jaipur to Delhi").json()["session_id"]
    body = chat(client, "train tomorrow for two", session_id=sid).json()
    assert body["session_id"] == sid and body["workflow_status"] == "awaiting_selection"
    assert body["results"]
    assert body["travel_request"] == {
        "origin": "Jaipur", "destination": "Delhi", "transport_mode": "train", "travel_date": "2026-11-22", "passenger_count": 2,
    }
    assert body["message"].startswith("I have everything I need: Jaipur → Delhi · train · Sun 22 Nov 2026 · 2 passengers.")
    assert body["missing_fields"] == []


def test_a_client_chosen_session_id_is_used(client, use_llm, fixed_clock):
    use_llm(StubLLM(structured=[Ex(origin="Jaipur")]))
    assert chat(client, session_id="my-session_1").json()["session_id"] == "my-session_1"
    assert client.get("/api/session/my-session_1").status_code == 200


def test_travel_request_is_omitted_until_something_is_known(client, use_llm, fixed_clock):
    use_llm(StubLLM(structured=[Ex(intent="other")]))
    body = chat(client, "hello").json()
    assert "travel_request" not in body and body["message"].startswith("Hi! I can help you search")


def test_message_is_stripped_and_wrapped_as_data_before_extraction(client, use_llm, fixed_clock):
    stub = use_llm(StubLLM(structured=[Ex()]))
    chat(client, "   hello   ")
    assert stub.calls[0][-1].content == "<user_message>\nhello\n</user_message>"


# ------------------------------------------------------------------ session endpoint
def test_get_session_returns_the_persisted_state(client, use_llm, fixed_clock):
    use_llm(StubLLM(structured=[Ex(origin="Jaipur", destination="Delhi")]))
    sid = chat(client).json()["session_id"]
    r = client.get(f"/api/session/{sid}")
    assert r.status_code == 200
    body = r.json()
    assert body["session_id"] == sid and body["workflow_status"] == "collecting_info"
    assert body["created_at"] and body["updated_at"]
    state = body["state"]
    assert state["travel_request"]["origin"] == "Jaipur" and state["missing_fields"] == ["transport_mode", "travel_date", "passenger_count"]
    assert state["awaiting_fields"] == ["transport_mode"] and state["search_results"] == []


def test_get_unknown_session_is_404(client):
    r = client.get("/api/session/does-not-exist")
    assert r.status_code == 404 and r.json()["error"] == "session_not_found"


@pytest.mark.parametrize("bad_id", ["a" * 65, "bad%20id", "semi;colon"])
def test_get_session_rejects_malformed_ids(client, bad_id):
    assert client.get(f"/api/session/{bad_id}").status_code == 422


# ------------------------------------------------------------------ request validation
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"message": ""},
        {"message": "   "},
        {"message": "x" * 2001},
        {"message": "hi", "session_id": "bad id!"},
        {"message": "hi", "session_id": "a" * 65},
        {"message": 123},
    ],
)
def test_chat_validation_errors(client, use_llm, payload):
    use_llm(StubLLM(structured=[Ex()]))
    r = client.post("/api/chat", json=payload)
    assert r.status_code == 422 and r.json()["error"] == "validation_error"


def test_validation_error_takes_priority_over_missing_llm_config(client):
    assert client.post("/api/chat", json={"message": ""}).status_code == 422


# ------------------------------------------------------------------ failures
def test_without_api_key_returns_503(client):
    r = chat(client)
    assert r.status_code == 503 and r.json()["error"] == "llm_not_configured"


def test_missing_provider_package_returns_503_not_500(client, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "fake-key")
    from app.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setattr("app.llm.factory.init_chat_model", lambda *a, **k: (_ for _ in ()).throw(ImportError("missing")))
    r = chat(client)
    assert r.status_code == 503 and r.json()["error"] == "llm_not_configured" and "pip install" in r.json()["message"]


def test_llm_failure_returns_502_without_leaking_details(client, use_llm, fixed_clock):
    use_llm(StubLLM(exc=RuntimeError("secret upstream detail")))
    r = chat(client)
    assert r.status_code == 502 and r.json()["error"] == "llm_error" and "secret upstream detail" not in r.text


def test_llm_timeout_returns_504(client, use_llm, fixed_clock):
    use_llm(StubLLM(exc=type("APITimeoutError", (Exception,), {})("slow")))
    r = chat(client)
    assert r.status_code == 504 and r.json()["error"] == "llm_timeout"


@pytest.mark.parametrize("bad_output", [None, "just text", {"passenger_count": "lots"}])
def test_unreadable_model_output_returns_502(client, use_llm, fixed_clock, bad_output):
    use_llm(StubLLM(structured=[bad_output]))
    assert chat(client).status_code == 502


def test_a_failed_turn_preserves_the_session(client, use_llm, fixed_clock):
    use_llm(StubLLM(structured=[Ex(origin="Jaipur", destination="Delhi")]))
    sid = chat(client).json()["session_id"]
    before = client.get(f"/api/session/{sid}").json()

    use_llm(StubLLM(exc=RuntimeError("model down")))
    assert chat(client, "more", session_id=sid).status_code == 502

    assert client.get(f"/api/session/{sid}").json() == before  # state and updated_at untouched

    use_llm(StubLLM(structured=[Ex(transport_mode="train")]))  # and the user can simply retry
    assert chat(client, "more", session_id=sid).json()["travel_request"]["transport_mode"] == "train"


def test_overlapping_requests_return_409(client, app, use_llm, fixed_clock):
    use_llm(StubLLM(structured=[Ex(origin="Jaipur")]))
    sid = chat(client).json()["session_id"]

    def rival_request_commits_first():
        with app.state.database.session() as s:
            repo = SessionRepository(s)
            current = repo.get(sid)
            repo.save(current.state, expected_version=current.version)

    use_llm(StubLLM(structured=[Ex(destination="Delhi")], on_invoke=rival_request_commits_first))
    r = chat(client, "b", session_id=sid)
    assert r.status_code == 409 and r.json()["error"] == "session_conflict"


def test_database_failure_returns_503(client, app, use_llm, fixed_clock, tmp_path):
    use_llm(StubLLM(structured=[Ex()]))
    app.dependency_overrides[get_database] = lambda: Database(f"sqlite:///{tmp_path}/no_such_dir/x.db")
    r = chat(client)
    assert r.status_code == 503 and r.json()["error"] == "database_error"
    assert "no_such_dir" not in r.text  # file paths are not leaked


# ------------------------------------------------------------------ health
def test_health_reports_database_ok(client):
    assert client.get("/api/health").json()["database"] == "ok"


def test_health_degrades_instead_of_failing_when_the_database_is_down(client, app, tmp_path):
    app.dependency_overrides[get_database] = lambda: Database(f"sqlite:///{tmp_path}/no_such_dir/x.db")
    r = client.get("/api/health")
    assert r.status_code == 200 and r.json()["status"] == "degraded" and r.json()["database"] == "error"
