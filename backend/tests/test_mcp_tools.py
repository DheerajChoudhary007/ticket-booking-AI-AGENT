"""The six MCP tools, exercised through the real client and the real MCP protocol (in-process transport)."""
from datetime import timedelta

import pytest

from app.domain.travel import DepartureTimePreference as T
from app.domain.travel import TravelClass as C
from app.errors import ToolExecutionError
from app.mcp_servers.contracts import BookingResponse, OptionResponse, PassengerDetail, SearchResponse
from tests.conftest import FIXED_NOW, PROVIDER_DAY

DAY = PROVIDER_DAY.isoformat()
ASHA = [{"name": "Asha Rao", "age": 30}]


def raw(tools, tool, **args):
    return tools._call(tool, args, retry_on_disconnect=False)


def search_args(**over):
    return {"origin": "Jaipur", "destination": "Delhi", "travel_date": DAY, "passenger_count": 2, **over}


def err(response: dict):
    assert response["ok"] is False, response
    return response["error"]


def first_train(tools, **kw):
    return tools.search_trains(origin="Jaipur", destination="Delhi", travel_date=PROVIDER_DAY, passenger_count=1, **kw).options[0]


def book(tools, option_id, session="s1", passengers=ASHA, confirmed=True):
    return raw(tools, "book_ticket", session_id=session, option_id=option_id, passenger_details=passengers, user_confirmed=confirmed)


# ======================================================================== discovery
def test_server_exposes_exactly_the_six_specified_tools():
    import asyncio

    from mcp import Client

    from app.mcp_servers.travel_server import create_server

    async def names():
        async with Client(create_server()) as c:
            return {t.name: t for t in (await c.list_tools()).tools}

    found = asyncio.run(names())
    assert set(found) == {"search_trains", "search_flights", "search_buses", "get_trip_details", "book_ticket", "get_booking_status"}
    assert all(t.output_schema for t in found.values())  # responses are described by a schema
    assert set(found["search_trains"].input_schema["properties"]) == {
        "origin", "destination", "travel_date", "passenger_count", "travel_class", "departure_time_preference", "budget"}
    assert set(found["search_flights"].input_schema["properties"]) == {
        "origin", "destination", "travel_date", "passenger_count", "departure_time_preference", "arrival_deadline", "budget"}
    assert set(found["search_buses"].input_schema["properties"]) == {
        "origin", "destination", "travel_date", "passenger_count", "departure_time_preference", "budget"}
    assert set(found["book_ticket"].input_schema["properties"]) == {"session_id", "option_id", "passenger_details", "user_confirmed"}
    assert "user_confirmed" not in found["book_ticket"].input_schema["required"]  # omitting it must mean "not confirmed"


# ======================================================================== search
def test_train_search_returns_sorted_priced_options(tools):
    r = tools.search_trains(origin="jaipur", destination="New Delhi", travel_date=PROVIDER_DAY, passenger_count=3)
    assert r.ok and r.options and (r.resolved_origin, r.resolved_destination) == ("Jaipur", "Delhi")
    assert r.unfiltered_count == len(r.options)
    assert [o.departure_time for o in r.options] == sorted(o.departure_time for o in r.options)
    for o in r.options:
        assert o.mode.value == "train" and o.is_mock and o.currency == "INR" and o.seats_available >= 3
        assert o.total_fare == pytest.approx(o.fare_per_passenger * 3)


def test_flight_and_bus_searches(tools):
    f = tools.search_flights(origin="Delhi", destination="Bombay", travel_date=PROVIDER_DAY, passenger_count=1)
    b = tools.search_buses(origin="Jaipur", destination="Delhi", travel_date=PROVIDER_DAY, passenger_count=1)
    assert f.ok and f.options and all(o.mode.value == "flight" for o in f.options) and f.resolved_destination == "Mumbai"
    assert b.ok and b.options and all(o.mode.value == "bus" for o in b.options)


def test_a_route_without_service_is_an_ok_empty_result_not_an_error(tools):
    r = tools.search_flights(origin="Jaipur", destination="Delhi", travel_date=PROVIDER_DAY, passenger_count=1)  # too close for flights
    assert r.ok and r.options == [] and r.unfiltered_count == 0 and r.error is None
    assert tools.search_flights(origin="Kota", destination="Delhi", travel_date=PROVIDER_DAY, passenger_count=1).options == []  # no airport


def test_class_filter(tools):
    every = tools.search_trains(origin="Jaipur", destination="Delhi", travel_date=PROVIDER_DAY, passenger_count=1)
    wanted = every.options[0].travel_class
    only = tools.search_trains(origin="Jaipur", destination="Delhi", travel_date=PROVIDER_DAY, passenger_count=1, travel_class=wanted)
    assert only.options and {o.travel_class for o in only.options} == {wanted} and only.unfiltered_count == every.unfiltered_count


def test_budget_filter_is_per_passenger_and_inclusive(tools):
    every = tools.search_trains(origin="Jaipur", destination="Delhi", travel_date=PROVIDER_DAY, passenger_count=4)
    cheapest = min(o.fare_per_passenger for o in every.options)
    exactly = tools.search_trains(origin="Jaipur", destination="Delhi", travel_date=PROVIDER_DAY, passenger_count=4, budget=cheapest)
    assert exactly.options and all(o.fare_per_passenger <= cheapest for o in exactly.options)
    none = tools.search_trains(origin="Jaipur", destination="Delhi", travel_date=PROVIDER_DAY, passenger_count=4, budget=cheapest - 1)
    assert none.ok and none.options == [] and none.unfiltered_count == every.unfiltered_count  # filters, not an absence of service


@pytest.mark.parametrize("pref,lo,hi", [(T.EARLY_MORNING, 4, 8), (T.MORNING, 8, 12), (T.AFTERNOON, 12, 16), (T.EVENING, 16, 20), (T.NIGHT, 20, 4)])
def test_departure_time_windows(tools, pref, lo, hi):
    seen = 0
    for offset in range(25):  # enough days to hit every window at least once
        r = tools.search_buses(origin="Delhi", destination="Mumbai", travel_date=PROVIDER_DAY + timedelta(days=offset), passenger_count=1, departure_time_preference=pref)
        for o in r.options:
            h = o.departure_time.hour
            assert (lo <= h < hi) if lo < hi else (h >= lo or h < hi)
            seen += 1
    assert seen > 0


def test_every_departure_time_window_partitions_the_day(tools):
    total = tools.search_buses(origin="Delhi", destination="Mumbai", travel_date=PROVIDER_DAY, passenger_count=1).options
    by_window = sum(len(tools.search_buses(origin="Delhi", destination="Mumbai", travel_date=PROVIDER_DAY, passenger_count=1, departure_time_preference=p).options) for p in T)
    assert by_window == len(total)


def test_arrival_deadline_applies_to_flights_only_same_day(tools):
    from datetime import time

    allowed = tools.search_flights(origin="Delhi", destination="Mumbai", travel_date=PROVIDER_DAY, passenger_count=1)
    deadline = time(14, 0)
    r = tools.search_flights(origin="Delhi", destination="Mumbai", travel_date=PROVIDER_DAY, passenger_count=1, arrival_deadline=deadline)
    assert all(o.arrival_day_offset == 0 and o.arrival_time <= deadline for o in r.options)
    assert {o.option_id for o in r.options} <= {o.option_id for o in allowed.options} and r.unfiltered_count == allowed.unfiltered_count


def test_passenger_count_excludes_options_without_enough_seats(tools, store, inventory):
    o = first_train(tools)
    store._conn.execute("INSERT INTO bookings VALUES ('BKAAAAAAAAAAAA','x',?,?,'{}')", (o.option_id, o.seats_available - 1))
    ids = lambda n: {x.option_id for x in tools.search_trains(origin="Jaipur", destination="Delhi", travel_date=PROVIDER_DAY, passenger_count=n).options}
    assert o.option_id in ids(1) and o.option_id not in ids(2)


def test_searching_today_hides_services_that_already_left(tools):
    r = tools.search_buses(origin="Jaipur", destination="Delhi", travel_date=FIXED_NOW.date(), passenger_count=1)
    assert r.ok and all(o.departure_time > FIXED_NOW.time() for o in r.options)


@pytest.mark.parametrize("origin,code,candidate", [("Atlantis", "unknown_location", None), ("Jaipure", "unknown_location", "Jaipur"), ("Aurangabad", "ambiguous_location", "Aurangabad (Bihar)")])
def test_unknown_and_ambiguous_places_come_back_with_candidates(tools, origin, code, candidate):
    e = err(raw(tools, "search_trains", **search_args(origin=origin)))
    assert e["code"] == code and (candidate is None or candidate in e["candidates"])


def test_ambiguous_destination_is_caught_too(tools):
    e = err(raw(tools, "search_buses", **search_args(destination="Bilaspur")))
    assert e["code"] == "ambiguous_location" and len(e["candidates"]) == 2


@pytest.mark.parametrize(
    "override",
    [
        dict(origin=""), dict(origin="   "), dict(origin="x" * 81), dict(destination=""),
        dict(origin="Delhi", destination="new delhi"),  # same place via an alias
        dict(travel_date="2026/11/24"), dict(travel_date="24-11-2026"), dict(travel_date="tomorrow"), dict(travel_date=""),
        dict(travel_date="2026-13-01"), dict(travel_date="2026-02-30"), dict(travel_date="20261124"),
        dict(travel_date=(FIXED_NOW.date() - timedelta(days=1)).isoformat()),  # yesterday
        dict(travel_date=(FIXED_NOW.date() + timedelta(days=366)).isoformat()),
        dict(passenger_count=0), dict(passenger_count=-1), dict(passenger_count=10),
        dict(travel_class="luxury"), dict(travel_class="business"),  # business does not exist on trains
        dict(departure_time_preference="teatime"), dict(budget=0), dict(budget=-5), dict(budget=10_000_001),
    ],
    ids=lambda o: "-".join(f"{k}={v!s:.20}" for k, v in o.items()),
)
def test_invalid_train_searches_are_rejected_with_a_structured_error(tools, override):
    assert err(raw(tools, "search_trains", **search_args(**override)))["code"] in {"invalid_input", "ambiguous_location", "unknown_location"}


@pytest.mark.parametrize("deadline", ["6pm", "24:00", "18:60", "1800", "18:0", "", "evening"])
def test_invalid_arrival_deadlines_are_rejected(tools, deadline):
    assert err(raw(tools, "search_flights", **search_args(origin="Delhi", destination="Mumbai", arrival_deadline=deadline)))["code"] == "invalid_input"


def test_the_boundary_dates_are_accepted(tools):
    for day in (FIXED_NOW.date(), FIXED_NOW.date() + timedelta(days=365)):
        assert raw(tools, "search_buses", **search_args(travel_date=day.isoformat()))["ok"] is True


@pytest.mark.parametrize("override", [dict(passenger_count="2"), dict(passenger_count=2.5), dict(passenger_count=None), dict(passenger_count=True), dict(travel_date=20261124), dict(origin=123), dict(budget="cheap"), dict(budget="100"), dict(budget=True)])
def test_wrongly_typed_arguments_are_rejected_by_the_protocol_layer(tools, override):
    with pytest.raises(ToolExecutionError):
        raw(tools, "search_trains", **search_args(**override))


def test_missing_required_arguments_are_rejected(tools):
    with pytest.raises(ToolExecutionError):
        raw(tools, "search_trains", origin="Jaipur")


def test_every_search_error_carries_a_code_and_a_message_but_no_options(tools):
    r = SearchResponse.model_validate(raw(tools, "search_trains", **search_args(origin="Atlantis")))
    assert not r.ok and r.error.message and r.options == [] and r.unfiltered_count == 0


# ======================================================================== get_trip_details
def test_trip_details_match_the_search_result(tools):
    o = first_train(tools)
    d = tools.get_trip_details(o.option_id)
    assert d.ok and d.option == o.model_copy(update={"total_fare": None})


@pytest.mark.parametrize("option_id,code", [("garbage", "invalid_input"), ("", "invalid_input"), ("TRN-JAI-DEL-20261124-99-SL", "option_not_found"), ("TRN-XXX-DEL-20261124-00-SL", "option_not_found")])
def test_trip_details_errors(tools, option_id, code):
    assert err(raw(tools, "get_trip_details", option_id=option_id))["code"] == code


def test_trip_details_show_seats_going_down_after_a_booking(tools):
    o = first_train(tools)
    book(tools, o.option_id, passengers=[{"name": "A", "age": 1}, {"name": "B", "age": 2}])
    assert tools.get_trip_details(o.option_id).option.seats_available == o.seats_available - 2


# ======================================================================== book_ticket: the confirmation gate
def test_booking_without_confirmation_is_refused_and_changes_nothing(tools, store):
    o = first_train(tools)
    e = err(book(tools, o.option_id, confirmed=False))
    assert e["code"] == "not_confirmed" and store.booked_seats(o.option_id) == 0


def test_omitting_user_confirmed_means_not_confirmed(tools, store):
    o = first_train(tools)
    e = err(raw(tools, "book_ticket", session_id="s1", option_id=o.option_id, passenger_details=ASHA))
    assert e["code"] == "not_confirmed" and store.booked_seats(o.option_id) == 0


@pytest.mark.parametrize("not_a_real_true", ["yes", "true", "True", "1", 1, 0, "confirmed", [True], {"ok": True}])
def test_only_a_real_boolean_true_counts_as_confirmation(tools, store, not_a_real_true):
    o = first_train(tools)
    with pytest.raises(ToolExecutionError):  # the protocol layer refuses non-booleans outright
        raw(tools, "book_ticket", session_id="s1", option_id=o.option_id, passenger_details=ASHA, user_confirmed=not_a_real_true)
    assert store.booked_seats(o.option_id) == 0


def test_the_confirmation_gate_is_checked_before_anything_else(tools, store):
    # Even garbage everywhere else: the answer is "not confirmed", and nothing was evaluated or touched.
    assert err(raw(tools, "book_ticket", session_id="bad id!", option_id="nope", passenger_details=[], user_confirmed=False))["code"] == "not_confirmed"


def test_client_refuses_non_boolean_confirmation_before_sending(tools):
    o = first_train(tools)
    for bad in (1, "yes", None):
        with pytest.raises(TypeError):
            tools.book_ticket(session_id="s1", option_id=o.option_id, passengers=[PassengerDetail(name="A", age=1)], user_confirmed=bad)


def test_refused_attempts_leave_no_booking_behind(tools, store):
    o = first_train(tools)
    book(tools, o.option_id, confirmed=False)
    assert store._conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 0


# ======================================================================== book_ticket: the happy path
def test_confirmed_booking_succeeds_and_is_priced(tools):
    o = first_train(tools)
    r = BookingResponse.model_validate(book(tools, o.option_id, passengers=[{"name": "Asha Rao", "age": 30, "gender": "female"}, {"name": "Ravi Rao", "age": 28}]))
    b = r.booking
    assert r.ok and not r.duplicate and b.status.value == "confirmed" and b.session_id == "s1" and b.option_id == o.option_id
    assert [p.name for p in b.passengers] == ["Asha Rao", "Ravi Rao"] and b.passengers[0].gender == "female"
    assert b.fare_per_passenger == o.fare_per_passenger and b.total_fare == round(o.fare_per_passenger * 2, 2)
    assert b.created_at == FIXED_NOW and b.option.option_id == o.option_id and b.option.total_fare == b.total_fare


def test_repeating_a_booking_is_idempotent(tools):
    o = first_train(tools)
    first = BookingResponse.model_validate(book(tools, o.option_id))
    again = BookingResponse.model_validate(book(tools, o.option_id))
    assert again.ok and again.duplicate and again.booking.booking_id == first.booking.booking_id
    assert tools.get_trip_details(o.option_id).option.seats_available == o.seats_available - 1


def test_booking_status_lookup(tools):
    o = first_train(tools)
    made = BookingResponse.model_validate(book(tools, o.option_id)).booking
    looked_up = tools.get_booking_status(made.booking_id)
    assert looked_up.ok and looked_up.booking == made and not looked_up.duplicate


@pytest.mark.parametrize("booking_id,code", [("BK000000000000", "booking_not_found"), ("garbage", "invalid_input"), ("bkabcdef012345", "invalid_input"), ("", "invalid_input"), ("BK12", "invalid_input")])
def test_booking_status_errors(tools, booking_id, code):
    assert err(raw(tools, "get_booking_status", booking_id=booking_id))["code"] == code


# ======================================================================== book_ticket: validation and availability
@pytest.mark.parametrize(
    "passengers",
    [
        [], [{"name": "A", "age": 1}] * 10, [{"age": 30}], [{"name": "Asha"}], [{"name": "Asha", "age": -1}], [{"name": "Asha", "age": 121}],
        [{"name": "Asha", "age": "x"}], [{"name": "1234", "age": 30}], [{"name": "Bob; DROP TABLE", "age": 30}],
        [{"name": "Asha", "age": 30, "email": "a@b.c"}], [{"name": "Asha", "age": 30, "aadhaar": "1234"}], [{"name": "Asha", "age": 30, "gender": "robot"}],
        [{"name": "As\x1bha", "age": 30}],
    ],
    ids=lambda p: str(p)[:50],
)
def test_invalid_passenger_details_are_rejected_and_nothing_is_booked(tools, store, passengers):
    o = first_train(tools)
    assert err(book(tools, o.option_id, passengers=passengers))["code"] == "invalid_input"
    assert store.booked_seats(o.option_id) == 0


def test_passenger_list_must_contain_objects(tools):
    o = first_train(tools)
    with pytest.raises(ToolExecutionError):
        book(tools, o.option_id, passengers=["Asha Rao"])


@pytest.mark.parametrize("session", ["", "bad id", "a" * 65, "semi;colon", "../etc"])
def test_invalid_session_ids_are_rejected(tools, session):
    assert err(book(tools, first_train(tools).option_id, session=session))["code"] == "invalid_input"


def test_invalid_and_unknown_options(tools):
    assert err(book(tools, "garbage"))["code"] == "invalid_input"
    assert err(book(tools, "TRN-JAI-DEL-20261124-99-SL"))["code"] == "option_not_found"


def test_a_service_that_has_already_departed_cannot_be_booked(tools, inventory):
    from app.domain.travel import TransportMode
    from app.mcp_servers.places import resolve_place

    departed = next(o for o in inventory._offers_for(TransportMode.BUS, resolve_place("Jaipur").place, resolve_place("Delhi").place, FIXED_NOW.date()) if not inventory.is_bookable(o))
    e = err(book(tools, departed.option.option_id))
    assert e["code"] == "invalid_input" and "departed" in e["message"]


def test_cannot_book_more_seats_than_remain(tools, store):
    o = first_train(tools)
    too_many = [{"name": f"P {chr(65 + i)}", "age": 20} for i in range(9)]
    store._conn.execute("INSERT INTO bookings VALUES ('BKAAAAAAAAAAAA','x',?,?,'{}')", (o.option_id, o.seats_available - 2))
    e = err(book(tools, o.option_id, passengers=too_many[:3]))
    assert e["code"] == "insufficient_seats" and "2" in e["message"]
    assert BookingResponse.model_validate(book(tools, o.option_id, passengers=too_many[:2])).ok  # exactly what is left
    assert tools.get_trip_details(o.option_id).option.seats_available == 0
    assert err(book(tools, o.option_id, session="another", passengers=too_many[:1]))["code"] == "insufficient_seats"


def test_a_sold_out_option_disappears_from_search_results(tools, store):
    o = first_train(tools)
    store._conn.execute("INSERT INTO bookings VALUES ('BKAAAAAAAAAAAA','x',?,?,'{}')", (o.option_id, o.seats_available))
    ids = {x.option_id for x in tools.search_trains(origin="Jaipur", destination="Delhi", travel_date=PROVIDER_DAY, passenger_count=1).options}
    assert o.option_id not in ids


def test_option_response_models_validate_what_the_server_sends(tools):
    assert OptionResponse.model_validate(raw(tools, "get_trip_details", option_id=first_train(tools).option_id)).ok
