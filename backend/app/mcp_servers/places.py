"""The mock provider's list of served places, with alias handling and ambiguity detection.

This lives on the *provider* side on purpose: which places exist is the provider's knowledge, so "unknown" and
"ambiguous" locations come back as tool errors that the agent turns into a clarifying question.
"""
import difflib
import math
import re
import unicodedata
from dataclasses import dataclass

from app.mcp_servers.contracts import ErrorCode


@dataclass(frozen=True)
class Place:
    name: str  # display name; includes the state where the bare name is ambiguous, e.g. "Aurangabad (Bihar)"
    state: str
    code: str  # 3 letters, unique
    lat: float
    lon: float
    has_airport: bool
    aliases: tuple[str, ...] = ()

    @property
    def base_name(self) -> str:
        return re.sub(r"\s*\(.*\)$", "", self.name)


def _p(name, state, code, lat, lon, airport, *aliases) -> Place:
    return Place(name, state, code, lat, lon, airport, tuple(aliases))


PLACES: tuple[Place, ...] = (
    _p("Delhi", "Delhi", "DEL", 28.61, 77.21, True, "new delhi", "delhi ncr", "ncr"),
    _p("Mumbai", "Maharashtra", "BOM", 19.08, 72.88, True, "bombay"),
    _p("Bengaluru", "Karnataka", "BLR", 12.97, 77.59, True, "bangalore"),
    _p("Chennai", "Tamil Nadu", "MAA", 13.08, 80.27, True, "madras"),
    _p("Kolkata", "West Bengal", "CCU", 22.57, 88.36, True, "calcutta"),
    _p("Hyderabad", "Telangana", "HYD", 17.39, 78.49, True),
    _p("Pune", "Maharashtra", "PNQ", 18.52, 73.86, True, "poona"),
    _p("Ahmedabad", "Gujarat", "AMD", 23.02, 72.57, True),
    _p("Jaipur", "Rajasthan", "JAI", 26.91, 75.79, True, "pink city"),
    _p("Jodhpur", "Rajasthan", "JDH", 26.24, 73.02, True),
    _p("Udaipur", "Rajasthan", "UDR", 24.59, 73.71, True),
    _p("Kota", "Rajasthan", "KTU", 25.18, 75.83, False),
    _p("Ajmer", "Rajasthan", "AJM", 26.45, 74.64, False),
    _p("Bikaner", "Rajasthan", "BKB", 28.02, 73.31, False),
    _p("Lucknow", "Uttar Pradesh", "LKO", 26.85, 80.95, True),
    _p("Agra", "Uttar Pradesh", "AGR", 27.18, 78.01, False),
    _p("Varanasi", "Uttar Pradesh", "VNS", 25.32, 82.97, True, "banaras", "benares"),
    _p("Prayagraj", "Uttar Pradesh", "IXD", 25.44, 81.85, True, "allahabad"),
    _p("Chandigarh", "Chandigarh", "IXC", 30.73, 76.78, True),
    _p("Amritsar", "Punjab", "ATQ", 31.63, 74.87, True),
    _p("Bhopal", "Madhya Pradesh", "BHO", 23.26, 77.41, True),
    _p("Indore", "Madhya Pradesh", "IDR", 22.72, 75.86, True),
    _p("Nagpur", "Maharashtra", "NAG", 21.15, 79.09, True),
    _p("Surat", "Gujarat", "STV", 21.17, 72.83, True),
    _p("Vadodara", "Gujarat", "BDQ", 22.31, 73.18, True, "baroda"),
    _p("Goa", "Goa", "GOI", 15.50, 73.83, True, "panaji", "panjim"),
    _p("Kochi", "Kerala", "COK", 9.93, 76.27, True, "cochin", "ernakulam"),
    _p("Thiruvananthapuram", "Kerala", "TRV", 8.52, 76.94, True, "trivandrum"),
    _p("Coimbatore", "Tamil Nadu", "CJB", 11.02, 76.96, True),
    _p("Mysuru", "Karnataka", "MYQ", 12.30, 76.64, False, "mysore"),
    _p("Visakhapatnam", "Andhra Pradesh", "VTZ", 17.69, 83.22, True, "vizag"),
    _p("Patna", "Bihar", "PAT", 25.59, 85.14, True),
    _p("Ranchi", "Jharkhand", "IXR", 23.34, 85.31, True),
    _p("Bhubaneswar", "Odisha", "BBI", 20.30, 85.82, True),
    _p("Guwahati", "Assam", "GAU", 26.14, 91.74, True),
    _p("Dehradun", "Uttarakhand", "DED", 30.32, 78.03, True),
    _p("Haridwar", "Uttarakhand", "HRD", 29.95, 78.16, False),
    _p("Shimla", "Himachal Pradesh", "SLV", 31.10, 77.17, False),
    _p("Gurugram", "Haryana", "GGN", 28.46, 77.03, False, "gurgaon"),
    # Bare names shared by two different towns: the provider must not guess.
    _p("Aurangabad (Maharashtra)", "Maharashtra", "IXU", 19.88, 75.34, True),
    _p("Aurangabad (Bihar)", "Bihar", "AUB", 24.75, 84.37, False),
    _p("Bilaspur (Chhattisgarh)", "Chhattisgarh", "PAB", 22.08, 82.15, True),
    _p("Bilaspur (Himachal Pradesh)", "Himachal Pradesh", "BLP", 31.34, 76.76, False),
)


def _norm(text: str) -> str:
    """Casefold, turn punctuation into spaces, collapse whitespace: 'Jaipur, Rajasthan' -> 'jaipur rajasthan'."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return " ".join("".join(ch if (ch.isalnum() or unicodedata.category(ch)[0] == "M") else " " for ch in folded).split())


_BY_CODE = {p.code: p for p in PLACES}
assert len(_BY_CODE) == len(PLACES), "place codes must be unique"

_EXACT: dict[str, Place] = {}
_BY_BASE: dict[str, list[Place]] = {}
for _place in PLACES:
    for _key in (_place.name, f"{_place.base_name} {_place.state}", *_place.aliases):
        _EXACT.setdefault(_norm(_key), _place)
    _BY_BASE.setdefault(_norm(_place.base_name), []).append(_place)


@dataclass(frozen=True)
class PlaceResolution:
    place: Place | None = None
    error_code: ErrorCode | None = None
    candidates: tuple[str, ...] = ()  # display names to offer the user


def get_place_by_code(code: str) -> Place | None:
    return _BY_CODE.get(code)


def resolve_place(query: str) -> PlaceResolution:
    q = _norm(query)
    if not q:
        return PlaceResolution(error_code=ErrorCode.UNKNOWN_LOCATION)
    if q in _EXACT:
        return PlaceResolution(place=_EXACT[q])

    shared = _BY_BASE.get(q, [])
    if len(shared) > 1:  # e.g. just "Aurangabad": we must not guess which one
        return PlaceResolution(error_code=ErrorCode.AMBIGUOUS_LOCATION, candidates=tuple(p.name for p in shared))

    universe = {**{_norm(p.name): p for p in PLACES}, **_BY_BASE_FIRST, **_ALIAS_INDEX}
    close = difflib.get_close_matches(q, list(universe), n=4, cutoff=0.75)
    names = tuple(dict.fromkeys(universe[c].name for c in close))[:3]
    return PlaceResolution(error_code=ErrorCode.UNKNOWN_LOCATION, candidates=names)


_BY_BASE_FIRST = {key: places[0] for key, places in _BY_BASE.items()}
_ALIAS_INDEX = {_norm(alias): p for p in PLACES for alias in p.aliases}


def distance_km(a: Place, b: Place) -> float:
    """Great-circle distance (haversine)."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a.lat, a.lon, b.lat, b.lon))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))
