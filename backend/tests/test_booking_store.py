import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta

import pytest

from app.domain.travel import TransportMode as M
from app.mcp_servers.bookings import BookingStore, SeatsUnavailable, ServiceDeparted
from app.mcp_servers.contracts import BOOKING_ID_RE, BOOKING_REFERENCE_RE, PassengerDetail
from app.mcp_servers.inventory import MockInventory
from app.mcp_servers.places import resolve_place
from tests.conftest import FIXED_NOW, PROVIDER_DAY


def passengers(n=1):
    return [PassengerDetail(name=f"Person {chr(65 + i)}", age=30 + i) for i in range(n)]


def offer(inventory, capacity=None):
    o = inventory.offers(M.TRAIN, resolve_place("Jaipur").place, resolve_place("Delhi").place, PROVIDER_DAY)[0]
    return replace(o, capacity=capacity) if capacity is not None else o


def test_book_then_get_roundtrip(store, inventory):
    o = offer(inventory)
    booking, duplicate = store.book(session_id="s1", offer=o, passengers=passengers(2), now=FIXED_NOW)
    assert duplicate is False and BOOKING_ID_RE.fullmatch(booking.booking_id) and BOOKING_REFERENCE_RE.fullmatch(booking.booking_reference)
    assert booking.status.value == "confirmed" and booking.created_at == FIXED_NOW
    assert booking.total_fare == round(o.option.fare_per_passenger * 2, 2) == booking.option.total_fare
    assert store.get(booking.booking_id) == booking
    assert store.booked_seats(o.option.option_id) == 2


def test_unknown_booking_is_none(store):
    assert store.get("BK000000000000") is None


def test_booking_ids_and_references_are_unique(store, inventory):
    o = offer(inventory, capacity=100)
    made = [store.book(session_id=f"s{i}", offer=o, passengers=passengers(), now=FIXED_NOW)[0] for i in range(30)]
    assert len({b.booking_id for b in made}) == 30 and len({b.booking_reference for b in made}) > 25


def test_repeating_a_booking_returns_the_original_and_uses_no_extra_seats(store, inventory):
    o = offer(inventory)
    first, d1 = store.book(session_id="s1", offer=o, passengers=passengers(2), now=FIXED_NOW)
    second, d2 = store.book(session_id="s1", offer=o, passengers=passengers(1), now=FIXED_NOW)  # even with different details
    assert (d1, d2) == (False, True) and second.booking_id == first.booking_id and len(second.passengers) == 2
    assert store.booked_seats(o.option.option_id) == 2


def test_different_sessions_book_the_same_option_independently(store, inventory):
    o = offer(inventory)
    a, _ = store.book(session_id="a", offer=o, passengers=passengers(), now=FIXED_NOW)
    b, _ = store.book(session_id="b", offer=o, passengers=passengers(), now=FIXED_NOW)
    assert a.booking_id != b.booking_id and store.booked_seats(o.option.option_id) == 2


def test_departure_blocks_new_bookings_but_preserves_idempotent_recovery(store, inventory):
    o = offer(inventory)
    first, _ = store.book(session_id="s1", offer=o, passengers=passengers(), now=FIXED_NOW)
    after_departure = o.departure + timedelta(minutes=1)
    with pytest.raises(ServiceDeparted):
        store.book(session_id="s2", offer=o, passengers=passengers(), now=after_departure)
    assert store.book(session_id="s1", offer=o, passengers=passengers(), now=after_departure) == (first, True)


def test_one_session_can_book_different_options(store, inventory):
    offers = inventory.offers(M.TRAIN, resolve_place("Jaipur").place, resolve_place("Delhi").place, PROVIDER_DAY)
    a, _ = store.book(session_id="s", offer=offers[0], passengers=passengers(), now=FIXED_NOW)
    b, dup = store.book(session_id="s", offer=offers[1], passengers=passengers(), now=FIXED_NOW)
    assert not dup and a.booking_id != b.booking_id


def test_cannot_book_more_seats_than_remain_and_nothing_is_stored(store, inventory):
    o = offer(inventory, capacity=3)
    with pytest.raises(SeatsUnavailable) as e:
        store.book(session_id="s", offer=o, passengers=passengers(4), now=FIXED_NOW)
    assert e.value.available == 3 and store.booked_seats(o.option.option_id) == 0


def test_booking_exactly_the_remaining_seats_works_then_the_option_is_sold_out(store, inventory):
    o = offer(inventory, capacity=3)
    store.book(session_id="a", offer=o, passengers=passengers(2), now=FIXED_NOW)
    store.book(session_id="b", offer=o, passengers=passengers(1), now=FIXED_NOW)
    with pytest.raises(SeatsUnavailable) as e:
        store.book(session_id="c", offer=o, passengers=passengers(1), now=FIXED_NOW)
    assert e.value.available == 0 and store.booked_seats(o.option.option_id) == 3


def test_a_failed_attempt_leaves_the_store_usable(store, inventory):
    o = offer(inventory, capacity=1)
    with pytest.raises(SeatsUnavailable):
        store.book(session_id="a", offer=o, passengers=passengers(2), now=FIXED_NOW)
    assert store.book(session_id="a", offer=o, passengers=passengers(1), now=FIXED_NOW)[1] is False


def test_threads_can_never_oversell(store, inventory):
    o = offer(inventory, capacity=5)
    start = threading.Barrier(20)

    def attempt(i):
        start.wait()
        try:
            store.book(session_id=f"s{i}", offer=o, passengers=passengers(), now=FIXED_NOW)
            return True
        except SeatsUnavailable:
            return False

    with ThreadPoolExecutor(20) as pool:
        results = list(pool.map(attempt, range(20)))
    assert results.count(True) == 5 and store.booked_seats(o.option.option_id) == 5


def test_threads_repeating_the_same_booking_create_exactly_one(store, inventory):
    o = offer(inventory, capacity=50)
    start = threading.Barrier(12)

    def attempt(_):
        start.wait()
        return store.book(session_id="same", offer=o, passengers=passengers(2), now=FIXED_NOW)

    with ThreadPoolExecutor(12) as pool:
        results = list(pool.map(attempt, range(12)))
    assert len({b.booking_id for b, _ in results}) == 1 and [d for _, d in results].count(False) == 1
    assert store.booked_seats(o.option.option_id) == 2


def test_bookings_survive_reopening_the_database_file(tmp_path):
    path = str(tmp_path / "provider.db")
    first = BookingStore(path)
    o = offer(MockInventory(first.booked_seats, lambda: FIXED_NOW))
    booking, _ = first.book(session_id="s", offer=o, passengers=passengers(2), now=FIXED_NOW)
    first.close()

    second = BookingStore(path)
    assert second.get(booking.booking_id) == booking and second.booked_seats(o.option.option_id) == 2
    again, dup = second.book(session_id="s", offer=o, passengers=passengers(2), now=FIXED_NOW)
    assert dup and again.booking_id == booking.booking_id
    second.close()


def test_separate_connections_to_one_file_cannot_oversell_either(tmp_path):
    """Like several server processes sharing one database: the write lock, not a Python lock, must protect seats."""
    path = str(tmp_path / "shared.db")
    stores = [BookingStore(path) for _ in range(4)]
    o = offer(MockInventory(stores[0].booked_seats, lambda: FIXED_NOW), capacity=6)
    start = threading.Barrier(16)

    def attempt(i):
        start.wait()
        try:
            stores[i % 4].book(session_id=f"s{i}", offer=o, passengers=passengers(), now=FIXED_NOW)
            return True
        except SeatsUnavailable:
            return False

    with ThreadPoolExecutor(16) as pool:
        results = list(pool.map(attempt, range(16)))
    assert results.count(True) == 6 and stores[0].booked_seats(o.option.option_id) == 6
    for s in stores:
        s.close()
