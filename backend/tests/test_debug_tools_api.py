from fastapi.testclient import TestClient

from app.api.deps import get_travel_tools
from app.main import create_app
from app.mcp_client import TravelToolClient
from app.mcp_servers.contracts import PassengerDetail
from mcp import StdioServerParameters
from tests.conftest import PROVIDER_DAY

BODY = {"origin": "Jaipur", "destination": "Delhi", "travel_date": PROVIDER_DAY.isoformat(), "transport_mode": "train", "passenger_count": 2}


def search(client, **over):
    return client.post("/api/debug/tools/search", json={**BODY, **over})


def test_search_routes_by_transport_mode(client, app, tools):
    app.dependency_overrides[get_travel_tools] = lambda: tools
    for mode, origin, destination in (("train", "Jaipur", "Delhi"), ("bus", "Jaipur", "Delhi"), ("flight", "Delhi", "Mumbai")):
        r = search(client, transport_mode=mode, origin=origin, destination=destination)
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] and body["options"] and {o["mode"] for o in body["options"]} == {mode}
        assert all(o["is_mock"] and o["total_fare"] > 0 for o in body["options"])


def test_class_budget_and_deadline_filters_over_http(client, app, tools):
    app.dependency_overrides[get_travel_tools] = lambda: tools
    every = search(client, transport_mode="flight", origin="Delhi", destination="Mumbai").json()["options"]
    cheapest = min(o["fare_per_passenger"] for o in every)
    r = search(client, transport_mode="flight", origin="Delhi", destination="Mumbai", budget=cheapest, arrival_deadline="23:59").json()
    assert r["options"] and all(o["fare_per_passenger"] <= cheapest for o in r["options"])


def test_no_service_is_a_normal_empty_answer(client, app, tools):
    app.dependency_overrides[get_travel_tools] = lambda: tools
    r = search(client, transport_mode="flight", origin="Jaipur", destination="Delhi")
    assert r.status_code == 200 and r.json()["ok"] and r.json()["options"] == []


def test_unknown_and_ambiguous_places_carry_candidates(client, app, tools):
    app.dependency_overrides[get_travel_tools] = lambda: tools
    unknown = search(client, origin="Jaipure").json()
    assert not unknown["ok"] and unknown["error"]["code"] == "unknown_location" and "Jaipur" in unknown["error"]["candidates"]
    ambiguous = search(client, destination="Aurangabad").json()
    assert ambiguous["error"]["code"] == "ambiguous_location" and len(ambiguous["error"]["candidates"]) == 2


def test_request_validation(client, app, tools):
    app.dependency_overrides[get_travel_tools] = lambda: tools
    for bad in (dict(passenger_count=0), dict(passenger_count=10), dict(travel_date="tomorrow"), dict(transport_mode="teleport"),
                dict(travel_class="luxury"), dict(budget=0), dict(origin="x" * 81)):
        r = search(client, **bad)
        assert r.status_code == 422 and r.json()["error"] == "validation_error", bad


def test_trip_and_booking_lookups(client, app, tools):
    app.dependency_overrides[get_travel_tools] = lambda: tools
    option = search(client).json()["options"][0]
    trip = client.get(f"/api/debug/tools/trip/{option['option_id']}").json()
    assert trip["ok"] and trip["option"]["option_id"] == option["option_id"]
    assert client.get("/api/debug/tools/trip/TRN-JAI-DEL-20261124-99-SL").json()["error"]["code"] == "option_not_found"

    made = tools.book_ticket(session_id="s", option_id=option["option_id"], passengers=[PassengerDetail(name="Asha", age=30)], user_confirmed=True)
    found = client.get(f"/api/debug/tools/booking/{made.booking.booking_id}").json()
    assert found["ok"] and found["booking"]["booking_reference"] == made.booking.booking_reference
    assert client.get("/api/debug/tools/booking/BK000000000000").json()["error"]["code"] == "booking_not_found"


def test_malformed_ids_in_the_url_are_rejected(client, app, tools):
    app.dependency_overrides[get_travel_tools] = lambda: tools
    assert client.get("/api/debug/tools/trip/" + "A" * 41).status_code == 422
    assert client.get("/api/debug/tools/trip/bad%20id").status_code == 422
    assert client.get("/api/debug/tools/booking/bad;id").status_code == 422


def test_there_is_no_booking_endpoint(client):
    for method in ("post", "put", "patch", "delete"):
        for path in ("/api/debug/tools/book", "/api/debug/tools/booking", "/api/debug/book", "/api/book"):
            assert getattr(client, method)(path).status_code in (404, 405)
    for path, methods in client.app.openapi()["paths"].items():
        if "book" in path:
            assert set(methods) == {"get"}


def test_a_dead_tool_server_is_a_clean_503(client, app):
    app.dependency_overrides[get_travel_tools] = lambda: TravelToolClient(StdioServerParameters(command="/nonexistent/server", args=[]), timeout_seconds=2)
    r = search(client)
    assert r.status_code == 503 and r.json()["error"] == "tool_unavailable" and "nonexistent" not in r.text


def test_debug_tool_endpoints_are_absent_in_production(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    from app.config import get_settings

    get_settings.cache_clear()
    c = TestClient(create_app(), raise_server_exceptions=False)
    assert c.post("/api/debug/tools/search", json=BODY).status_code == 404
    assert c.get("/api/debug/tools/trip/TRN-JAI-DEL-20261124-00-SL").status_code == 404


def test_the_tool_client_is_created_lazily_and_closed_on_shutdown():
    app = create_app()
    assert app.state.travel_tools._conn is None  # importing/creating the app starts no subprocess
    with TestClient(app):
        pass  # lifespan start and shutdown
    assert app.state.travel_tools._closed
