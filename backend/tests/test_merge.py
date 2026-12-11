from app.domain.merge import merge_travel_request
from app.domain.travel import TravelClass, TravelRequest, TransportMode

BASE = dict(origin="Jaipur", destination="Delhi", travel_date="2026-11-22", transport_mode="train", passenger_count=2)


def req(**over) -> TravelRequest:
    return TravelRequest(**{**BASE, **over})


def test_preserves_existing_details_and_adds_new_ones():
    r = merge_travel_request(TravelRequest(origin="Jaipur", destination="Delhi"), TravelRequest(passenger_count=2))
    assert (r.request.origin, r.request.destination, r.request.passenger_count) == ("Jaipur", "Delhi", 2)
    assert r.added == ["passenger_count"] and not r.changed and not r.cleared


def test_new_value_overrides_old_as_a_correction():
    r = merge_travel_request(req(), TravelRequest(destination="Agra"))
    assert r.request.destination == "Agra" and r.request.origin == "Jaipur"
    assert [(c.field, c.old, c.new) for c in r.changed] == [("destination", "Delhi", "Agra")]
    assert not r.added


def test_restating_the_same_value_is_a_noop():
    r = merge_travel_request(req(), TravelRequest(origin="Jaipur", passenger_count=2))
    assert not r.any_change and r.request == req()


def test_empty_update_changes_nothing():
    assert not merge_travel_request(req(), TravelRequest()).any_change


def test_inputs_are_not_mutated():
    cur, upd = req(), TravelRequest(destination="Agra")
    merge_travel_request(cur, upd, clear=["passenger_count"])
    assert cur.destination == "Delhi" and cur.passenger_count == 2 and upd.origin is None


def test_clear_empties_fields():
    r = merge_travel_request(req(budget=1500, special_requirements=["wheelchair"]), TravelRequest(), clear=["budget", "special_requirements"])
    assert r.request.budget is None and r.request.special_requirements == []
    assert r.cleared == ["budget", "special_requirements"]


def test_clearing_an_already_empty_field_reports_nothing():
    assert merge_travel_request(req(), TravelRequest(), clear=["budget"]).cleared == []


def test_a_field_set_in_the_same_message_is_not_cleared():
    r = merge_travel_request(req(budget=1000), TravelRequest(budget=2000), clear=["budget"])
    assert r.request.budget == 2000 and r.cleared == []


def test_unknown_clear_names_are_ignored():
    r = merge_travel_request(req(), TravelRequest(), clear=["session_id", "model_config", "nonsense"])
    assert not r.any_change and r.request == req()


def test_can_clear_a_mandatory_field():
    r = merge_travel_request(req(), TravelRequest(), clear=["travel_date"])
    assert r.request.travel_date is None and r.cleared == ["travel_date"]


def test_special_requirements_accumulate_without_duplicates():
    r = merge_travel_request(req(special_requirements=["wheelchair"]), TravelRequest(special_requirements=["Wheelchair", "extra luggage"]))
    assert r.request.special_requirements == ["wheelchair", "extra luggage"]
    assert [c.field for c in r.changed] == ["special_requirements"]


def test_first_special_requirement_counts_as_added():
    r = merge_travel_request(req(), TravelRequest(special_requirements=["wheelchair"]))
    assert r.added == ["special_requirements"]


def test_class_dropped_when_mode_changes_and_it_no_longer_applies():
    cur = req(transport_mode="flight", travel_class="business")
    r = merge_travel_request(cur, TravelRequest(transport_mode="train"))
    assert r.request.transport_mode is TransportMode.TRAIN and r.request.travel_class is None
    assert [(d.field, d.value, d.reason) for d in r.dropped] == [("travel_class", TravelClass.BUSINESS, "not available for train")]


def test_class_kept_when_still_valid_for_new_mode():
    r = merge_travel_request(req(transport_mode="bus", travel_class="sleeper"), TravelRequest(transport_mode="train"))
    assert r.request.travel_class is TravelClass.SLEEPER and not r.dropped


def test_class_given_before_mode_is_dropped_once_an_incompatible_mode_arrives():
    r = merge_travel_request(TravelRequest(travel_class="business"), TravelRequest(transport_mode="train"))
    assert r.request.travel_class is None and r.dropped[0].field == "travel_class"


def test_incompatible_class_in_the_same_update_is_dropped_not_stored():
    r = merge_travel_request(req(), TravelRequest(travel_class="business"))  # business doesn't exist on trains
    assert r.request.travel_class is None
    assert "travel_class" not in r.added and r.dropped[0].value is TravelClass.BUSINESS


def test_merge_result_always_satisfies_class_mode_invariant():
    r = merge_travel_request(req(transport_mode="flight", travel_class="economy"), TravelRequest(transport_mode="bus"))
    assert r.request.travel_class is None
