"""Deterministic mock inventory.

Everything is generated from (mode, origin, destination, date) by seeding Python's `random.Random` with a string,
which is stable across processes and machines (unlike hash()). So the same search always returns the same
services and option ids, a get_trip_details() call can rebuild an option from its id alone, and tests are
repeatable. Only *seat availability* changes over time, because bookings consume seats.

Fictional operators ("Demo Rail/Air/Travels") are used on purpose: this is not real timetable or fare data.
"""
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from app.domain.travel import TransportMode, TravelClass
from app.mcp_servers.contracts import OPTION_ID_RE, TravelOption
from app.mcp_servers.places import Place, distance_km, get_place_by_code

_MODE_PREFIX = {TransportMode.TRAIN: "TRN", TransportMode.FLIGHT: "FLT", TransportMode.BUS: "BUS"}
_PREFIX_MODE = {v: k for k, v in _MODE_PREFIX.items()}

_CLASS_CODE = {
    TravelClass.SLEEPER: "SL", TravelClass.AC_3_TIER: "3A", TravelClass.AC_2_TIER: "2A", TravelClass.AC_1_TIER: "1A",
    TravelClass.CHAIR_CAR: "CC", TravelClass.SEATER: "ST", TravelClass.AC: "AC", TravelClass.NON_AC: "NA",
    TravelClass.ECONOMY: "EC", TravelClass.PREMIUM_ECONOMY: "PE", TravelClass.BUSINESS: "BC", TravelClass.FIRST: "FC",
}
_CODE_CLASS = {v: k for k, v in _CLASS_CODE.items()}
assert len(_CODE_CLASS) == len(_CLASS_CODE)

_TRAIN_RATE = {  # INR per km
    TravelClass.SLEEPER: 0.55, TravelClass.CHAIR_CAR: 1.10, TravelClass.AC_3_TIER: 1.45,
    TravelClass.AC_2_TIER: 2.10, TravelClass.AC_1_TIER: 3.60,
}
_BUS_RATE = {TravelClass.NON_AC: 0.90, TravelClass.SEATER: 1.00, TravelClass.AC: 1.50, TravelClass.SLEEPER: 1.90}
_DAY_TRAIN_CLASSES = [TravelClass.CHAIR_CAR, TravelClass.AC_3_TIER, TravelClass.AC_2_TIER, TravelClass.SLEEPER]
_NIGHT_TRAIN_CLASSES = [TravelClass.SLEEPER, TravelClass.AC_3_TIER, TravelClass.AC_2_TIER, TravelClass.AC_1_TIER]
_CLASS_ORDER = list(_CLASS_CODE)  # stable ordering for options of one service


def _rng(*parts: object) -> random.Random:
    return random.Random("|".join(str(p) for p in parts))


def _round(value: float, step: int, minimum: int) -> float:
    return float(max(minimum, int(round(value / step)) * step))


def _spread_times(rng: random.Random, n: int) -> list[int]:
    """n departure times (minutes after midnight) spread across the day, rounded to 5 minutes, sorted."""
    slot = 1440 / n
    times = [int(i * slot + slot / 2 + rng.uniform(-0.35, 0.35) * slot) % 1440 // 5 * 5 for i in range(n)]
    return sorted(times)


@dataclass(frozen=True)
class _ClassOffer:
    travel_class: TravelClass
    fare: float
    capacity: int


@dataclass(frozen=True)
class _Service:
    index: int
    number: str
    name: str
    operator: str
    departure_minutes: int
    duration_minutes: int
    classes: tuple[_ClassOffer, ...]


def _train_services(origin: Place, dest: Place, d: date) -> list[_Service]:
    road = distance_km(origin, dest) * 1.25
    if road < 30:
        return []
    rng = _rng("TRN", origin.code, dest.code, d)
    duration = int(_round(road / 55 * 60 + 20, 5, 15))
    pool = _DAY_TRAIN_CLASSES if duration <= 480 else _NIGHT_TRAIN_CLASSES
    services = []
    for i, dep in enumerate(_spread_times(rng, rng.randint(3, 5))):
        srng = _rng("TRN", origin.code, dest.code, d, i)
        chosen = sorted(srng.sample(pool, k=srng.randint(2, 3)), key=_CLASS_ORDER.index)
        offers = tuple(
            _ClassOffer(
                c,
                _round(_TRAIN_RATE[c] * road * srng.uniform(0.92, 1.08), 5, 70),
                srng.randint(4, 18) if c is TravelClass.AC_1_TIER else srng.randint(8, 72),
            )
            for c in chosen
        )
        services.append(_Service(i, str(srng.randint(12000, 22999)), f"{origin.base_name}–{dest.base_name} Express", "Demo Rail", dep, duration, offers))
    return services


def _flight_services(origin: Place, dest: Place, d: date) -> list[_Service]:
    dist = distance_km(origin, dest)
    if not (origin.has_airport and dest.has_airport) or dist < 250:
        return []
    rng = _rng("FLT", origin.code, dest.code, d)
    duration = int(_round(dist / 700 * 60 + 55, 5, 45))
    services = []
    for i, dep in enumerate(_spread_times(rng, rng.randint(3, 5))):
        srng = _rng("FLT", origin.code, dest.code, d, i)
        economy = _round((2200 + 5.5 * dist) * srng.uniform(0.9, 1.15), 10, 1500)
        offers = [_ClassOffer(TravelClass.ECONOMY, economy, srng.randint(20, 120))]
        if srng.random() < 0.4:
            offers.append(_ClassOffer(TravelClass.BUSINESS, _round(economy * srng.uniform(2.4, 3.0), 10, 3000), srng.randint(4, 16)))
        number = f"DA{srng.randint(100, 999)}"
        services.append(_Service(i, number, f"Demo Air {number}", "Demo Air", dep, duration, tuple(offers)))
    return services


def _bus_services(origin: Place, dest: Place, d: date) -> list[_Service]:
    road = distance_km(origin, dest) * 1.3
    if road < 20:
        return []
    rng = _rng("BUS", origin.code, dest.code, d)
    duration = int(_round(road / 45 * 60 + 15, 5, 15))
    services = []
    for i, dep in enumerate(_spread_times(rng, rng.randint(4, 6))):
        srng = _rng("BUS", origin.code, dest.code, d, i)
        cls = srng.choice([TravelClass.NON_AC, TravelClass.SEATER, TravelClass.AC, TravelClass.SLEEPER])
        offer = _ClassOffer(cls, _round(_BUS_RATE[cls] * road * srng.uniform(0.92, 1.1), 5, 60), srng.randint(6, 40))
        services.append(_Service(i, f"DT{srng.randint(100, 999)}", f"{origin.base_name}–{dest.base_name} Coach", "Demo Travels", dep, duration, (offer,)))
    return services


_GENERATORS = {TransportMode.TRAIN: _train_services, TransportMode.FLIGHT: _flight_services, TransportMode.BUS: _bus_services}


@dataclass(frozen=True)
class Offer:
    option: TravelOption  # seats_available is already net of existing bookings
    capacity: int  # seats before any booking, used for the atomic check at booking time
    departure: datetime  # timezone-aware, in the provider's timezone


class MockInventory:
    def __init__(self, booked_seats: Callable[[str], int], now_fn: Callable[[], datetime]):
        self._booked_seats = booked_seats
        self._now = now_fn

    def _offers_for(self, mode: TransportMode, origin: Place, dest: Place, d: date) -> list[Offer]:
        tz = self._now().tzinfo
        offers: list[Offer] = []
        for svc in _GENERATORS[mode](origin, dest, d):
            total = svc.departure_minutes + svc.duration_minutes
            for co in svc.classes:
                option_id = f"{_MODE_PREFIX[mode]}-{origin.code}-{dest.code}-{d:%Y%m%d}-{svc.index:02d}-{_CLASS_CODE[co.travel_class]}"
                option = TravelOption(
                    option_id=option_id, mode=mode, operator=svc.operator, service_name=svc.name, service_number=svc.number,
                    origin=origin.base_name, destination=dest.base_name, travel_date=d,
                    departure_time=time(svc.departure_minutes // 60, svc.departure_minutes % 60),
                    arrival_time=time(total % 1440 // 60, total % 1440 % 60), arrival_day_offset=total // 1440,
                    duration_minutes=svc.duration_minutes, travel_class=co.travel_class, fare_per_passenger=co.fare,
                    seats_available=max(0, co.capacity - self._booked_seats(option_id)),
                )
                departure = datetime.combine(d, option.departure_time, tzinfo=tz)
                offers.append(Offer(option, co.capacity, departure))
        return offers

    def offers(self, mode: TransportMode, origin: Place, dest: Place, d: date) -> list[Offer]:
        """All services for the route/date that have not already departed, in departure order."""
        now = self._now()
        return [o for o in self._offers_for(mode, origin, dest, d) if o.departure > now]

    def get_offer(self, option_id: str) -> Offer | None:
        """Rebuild an offer from its id alone. None for ids that don't match a generated service/class."""
        m = OPTION_ID_RE.fullmatch(option_id)
        if not m:
            return None
        prefix, o_code, d_code, day, index, cls_code = m.groups()
        origin, dest, cls = get_place_by_code(o_code), get_place_by_code(d_code), _CODE_CLASS.get(cls_code)
        if origin is None or dest is None or origin == dest or cls is None:
            return None
        try:
            d = datetime.strptime(day, "%Y%m%d").date()
        except ValueError:
            return None
        for offer in self._offers_for(_PREFIX_MODE[prefix], origin, dest, d):
            if offer.option.option_id == option_id:
                return offer
        return None

    def is_bookable(self, offer: Offer) -> bool:
        return offer.departure > self._now()


def provider_today(now: datetime) -> date:
    return now.date()


def latest_bookable_date(now: datetime, days: int = 365) -> date:
    return now.date() + timedelta(days=days)
