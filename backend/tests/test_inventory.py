import json
import os
import random
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from app.domain.travel import TransportMode as M
from app.domain.validation import CLASSES_BY_MODE
from app.mcp_servers.contracts import OPTION_ID_RE
from app.mcp_servers.inventory import MockInventory
from app.mcp_servers.places import PLACES, resolve_place
from tests.conftest import FIXED_NOW, PROVIDER_DAY

JAI, DEL, BOM, KOTA = (resolve_place(n).place for n in ("Jaipur", "Delhi", "Mumbai", "Kota"))


def snapshot(inv, mode=M.TRAIN, a=JAI, b=DEL, d=PROVIDER_DAY):
    return [(o.option.option_id, o.option.fare_per_passenger, o.option.departure_time.isoformat(), o.capacity) for o in inv.offers(mode, a, b, d)]


def test_same_search_gives_the_same_options_every_time(inventory, store):
    other = MockInventory(store.booked_seats, lambda: FIXED_NOW)  # a brand-new instance
    assert snapshot(inventory) == snapshot(inventory) == snapshot(other) and snapshot(inventory)


def test_options_are_identical_across_processes_regardless_of_hash_seed(tmp_path):
    """Seeding with a string must not depend on Python's per-process hash randomisation."""
    code = (
        "import json; from datetime import datetime, timedelta; from zoneinfo import ZoneInfo\n"
        "from app.domain.travel import TransportMode as M\n"
        "from app.mcp_servers.inventory import MockInventory; from app.mcp_servers.places import resolve_place\n"
        "now = datetime(2026, 11, 21, 10, 0, tzinfo=ZoneInfo('Asia/Kolkata')); inv = MockInventory(lambda _: 0, lambda: now)\n"
        "a, b, d = resolve_place('Delhi').place, resolve_place('Mumbai').place, (now + timedelta(days=3)).date()\n"
        "print(json.dumps([[o.option.option_id, o.option.fare_per_passenger, o.capacity] for m in M for o in inv.offers(m, a, b, d)]))\n"
    )
    outputs = []
    for seed in ("0", "1", "12345"):
        env = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": os.getcwd()}
        outputs.append(subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, check=True).stdout)
    assert outputs[0] == outputs[1] == outputs[2] and json.loads(outputs[0])


def test_different_dates_give_different_timetables(inventory):
    timetables = {tuple(o[2] for o in snapshot(inventory, d=PROVIDER_DAY + timedelta(days=i))) for i in range(10)}
    assert len(timetables) > 1


def test_invariants_hold_across_many_routes_modes_and_dates(inventory):
    rng = random.Random(7)
    pairs = [(a, b) for a in PLACES for b in PLACES if a != b]
    checked = 0
    for a, b in rng.sample(pairs, 80):
        for mode in M:
            d = PROVIDER_DAY + timedelta(days=rng.randint(0, 200))
            offers = inventory.offers(mode, a, b, d)
            ids = [o.option.option_id for o in offers]
            assert len(ids) == len(set(ids))
            deps = [o.departure for o in offers]
            assert deps == sorted(deps)
            for o in offers:
                x = o.option
                assert OPTION_ID_RE.fullmatch(x.option_id) and x.mode is mode and x.travel_date == d
                assert x.travel_class in CLASSES_BY_MODE[mode]
                assert (x.origin, x.destination) == (a.base_name, b.base_name)
                assert x.fare_per_passenger > 0 and x.fare_per_passenger % 5 == 0 and x.is_mock
                assert 0 <= x.seats_available <= o.capacity and x.duration_minutes > 0
                dep = x.departure_time.hour * 60 + x.departure_time.minute
                arr = x.arrival_time.hour * 60 + x.arrival_time.minute
                assert (dep + x.duration_minutes) == arr + 1440 * x.arrival_day_offset  # arrival is consistent
                assert o.departure.date() == d and o.departure.tzinfo is not None
                checked += 1
    assert checked > 200


@pytest.mark.parametrize("a,b,expected_flights", [(DEL, BOM, True), (JAI, DEL, False), (KOTA, DEL, False), (DEL, KOTA, False), (BOM, DEL, True)])
def test_flights_need_airports_and_a_long_enough_route(inventory, a, b, expected_flights):
    assert bool(inventory.offers(M.FLIGHT, a, b, PROVIDER_DAY)) is expected_flights


def test_trains_and_buses_serve_ordinary_routes_and_flights_offer_business_sometimes(inventory):
    assert inventory.offers(M.TRAIN, JAI, DEL, PROVIDER_DAY) and inventory.offers(M.BUS, JAI, DEL, PROVIDER_DAY)
    classes = {o.option.travel_class.value for i in range(30) for o in inventory.offers(M.FLIGHT, DEL, BOM, PROVIDER_DAY + timedelta(days=i))}
    assert classes == {"economy", "business"}


def test_every_offer_can_be_rebuilt_from_its_id_alone(inventory):
    for mode, a, b in ((M.TRAIN, JAI, DEL), (M.BUS, JAI, DEL), (M.FLIGHT, DEL, BOM)):
        for offer in inventory.offers(mode, a, b, PROVIDER_DAY):
            assert inventory.get_offer(offer.option.option_id) == offer


def test_ids_that_do_not_correspond_to_a_real_option_are_rejected(inventory):
    real = inventory.offers(M.TRAIN, JAI, DEL, PROVIDER_DAY)[0].option.option_id  # e.g. TRN-JAI-DEL-20261124-00-XX
    prefix = real.rsplit("-", 2)[0]
    for bad in (
        "garbage", "", "TRN-JAI-DEL-20261124-00", f"{prefix}-99-SL", f"{prefix}-00-EC",  # EC = economy: not a train class
        "TRN-XXX-DEL-20261124-00-SL", "TRN-JAI-JAI-20261124-00-SL", "TRN-JAI-DEL-20261340-00-SL", "TRN-JAI-DEL-20260230-00-SL",
        real.replace("TRN", "FLT"), real.lower(), real + " ", "TRN-JAI-DEL-20261124-00-ZZ",
    ):
        assert inventory.get_offer(bad) is None, bad


def test_class_not_offered_on_that_particular_service_is_not_found(inventory):
    offers = inventory.offers(M.TRAIN, JAI, DEL, PROVIDER_DAY)
    service = offers[0].option.option_id.rsplit("-", 1)[0]
    offered = {o.option.option_id for o in offers if o.option.option_id.startswith(service)}
    missing = [f"{service}-{code}" for code in ("SL", "3A", "2A", "1A", "CC") if f"{service}-{code}" not in offered]
    assert missing and all(inventory.get_offer(m) is None for m in missing)


def test_services_that_already_departed_are_hidden_from_todays_search(inventory):
    today = FIXED_NOW.date()  # clock is 10:00
    visible = inventory.offers(M.BUS, JAI, DEL, today)
    assert all(o.departure > FIXED_NOW for o in visible)
    everything = inventory._offers_for(M.BUS, JAI, DEL, today)
    assert len(visible) < len(everything) and any(not inventory.is_bookable(o) for o in everything)
    assert inventory.get_offer(next(o for o in everything if not inventory.is_bookable(o)).option.option_id) is not None


def test_a_search_at_midnight_sees_the_whole_day():
    midnight = FIXED_NOW.replace(hour=0, minute=0)
    inv = MockInventory(lambda _: 0, lambda: midnight)
    assert len(inv.offers(M.BUS, JAI, DEL, midnight.date())) == len(inv._offers_for(M.BUS, JAI, DEL, midnight.date()))


def test_bookings_reduce_seats_but_never_capacity_and_never_below_zero(store, inventory):
    first = inventory.offers(M.TRAIN, JAI, DEL, PROVIDER_DAY)[0]
    oid, cap = first.option.option_id, first.capacity
    assert first.option.seats_available == cap
    store._conn.execute("INSERT INTO bookings VALUES ('BKAAAAAAAAAAAA','s',?,?,'{}')", (oid, 3))
    again = inventory.get_offer(oid)
    assert again.option.seats_available == cap - 3 and again.capacity == cap
    store._conn.execute("UPDATE bookings SET passenger_count = ?", (cap + 50,))
    assert inventory.get_offer(oid).option.seats_available == 0


def test_departure_is_timezone_aware_in_the_providers_zone(inventory):
    o = inventory.offers(M.TRAIN, JAI, DEL, PROVIDER_DAY)[0]
    assert o.departure.utcoffset() == timedelta(hours=5, minutes=30) and replace(o, capacity=1).capacity == 1
    assert isinstance(o.departure, datetime)
