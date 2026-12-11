import pytest

from app.mcp_servers.contracts import ErrorCode
from app.mcp_servers.places import PLACES, distance_km, get_place_by_code, resolve_place


def name_of(query):
    r = resolve_place(query)
    assert r.place is not None, (query, r)
    return r.place.name


@pytest.mark.parametrize(
    "query,expected",
    [
        ("Jaipur", "Jaipur"), ("jaipur", "Jaipur"), ("  JAIPUR  ", "Jaipur"), ("Jaipur, Rajasthan", "Jaipur"),
        ("New Delhi", "Delhi"), ("new   delhi", "Delhi"), ("Bombay", "Mumbai"), ("bangalore", "Bengaluru"),
        ("Calcutta", "Kolkata"), ("Trivandrum", "Thiruvananthapuram"), ("gurgaon", "Gurugram"),
        ("Aurangabad Bihar", "Aurangabad (Bihar)"), ("Aurangabad, Maharashtra", "Aurangabad (Maharashtra)"),
        ("Aurangabad (Bihar)", "Aurangabad (Bihar)"), ("bilaspur himachal pradesh", "Bilaspur (Himachal Pradesh)"),
    ],
)
def test_resolves_names_aliases_and_qualified_names(query, expected):
    assert name_of(query) == expected


@pytest.mark.parametrize("query,candidates", [
    ("Aurangabad", ("Aurangabad (Maharashtra)", "Aurangabad (Bihar)")),
    ("bilaspur", ("Bilaspur (Chhattisgarh)", "Bilaspur (Himachal Pradesh)")),
])
def test_shared_names_are_ambiguous_and_never_guessed(query, candidates):
    r = resolve_place(query)
    assert r.place is None and r.error_code is ErrorCode.AMBIGUOUS_LOCATION and set(r.candidates) == set(candidates)


@pytest.mark.parametrize("query,suggestion", [("Jaipure", "Jaipur"), ("Bangalor", "Bengaluru"), ("Delih", "Delhi"), ("Hydrabad", "Hyderabad")])
def test_typos_get_suggestions_but_are_not_silently_accepted(query, suggestion):
    r = resolve_place(query)
    assert r.place is None and r.error_code is ErrorCode.UNKNOWN_LOCATION and suggestion in r.candidates


@pytest.mark.parametrize("query", ["Atlantis", "", "   ", "!!!", "12345", "💥", "x" * 5000, "Jaipur\x00", "\n"])
def test_unknown_or_hostile_input_is_rejected_without_crashing(query):
    r = resolve_place(query)
    if r.place is not None:  # "Jaipur\x00" may normalise to Jaipur; that is fine, anything else must be unknown
        assert r.place.name == "Jaipur"
    else:
        assert r.error_code is ErrorCode.UNKNOWN_LOCATION


def test_every_place_resolves_by_its_own_name_state_and_aliases():
    for p in PLACES:
        assert resolve_place(p.name).place == p
        assert resolve_place(f"{p.base_name}, {p.state}").place == p
        for alias in p.aliases:
            assert resolve_place(alias).place == p, (p.name, alias)


def test_codes_are_unique_three_letter_uppercase_and_lookup_works():
    codes = [p.code for p in PLACES]
    assert len(codes) == len(set(codes)) and all(len(c) == 3 and c.isalpha() and c.isupper() for c in codes)
    assert all(get_place_by_code(p.code) == p for p in PLACES) and get_place_by_code("ZZZ") is None


def test_distance_is_symmetric_zero_for_same_place_and_plausible():
    jai, dele, bom = (resolve_place(n).place for n in ("Jaipur", "Delhi", "Mumbai"))
    assert distance_km(jai, dele) == pytest.approx(distance_km(dele, jai))
    assert distance_km(jai, jai) == pytest.approx(0)
    assert 200 < distance_km(jai, dele) < 260 and 1050 < distance_km(dele, bom) < 1250


def test_airports_are_only_where_expected():
    assert resolve_place("Delhi").place.has_airport and not resolve_place("Kota").place.has_airport
