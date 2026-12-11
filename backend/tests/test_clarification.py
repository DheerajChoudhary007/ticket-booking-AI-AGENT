from datetime import date, time

import pytest

from app.agent.clarification import QUESTIONS, plan_question
from app.agent.responses import compose_reply, describe_request, format_value
from app.agent.schemas import Intent
from app.domain.issues import FieldIssue, IssueCode
from app.domain.merge import DroppedField, FieldChange, MergeResult, merge_travel_request
from app.domain.travel import TravelClass, TravelRequest
from app.domain.validation import MANDATORY_FIELDS

NO_CHANGE = MergeResult(request=TravelRequest())


def issue(field, code=IssueCode.INVALID_VALUE, msg="bad"):
    return FieldIssue(field=field, code=code, message=msg)


# ------------------------------------------------------------------ question planning
def test_asks_for_route_first_when_everything_is_missing():
    q = plan_question(list(MANDATORY_FIELDS), [], {})
    assert q.key == "origin+destination" and q.fields == ("origin", "destination") and q.ask_number == 1


def test_asks_only_about_what_is_missing_in_the_route():
    assert plan_question(["origin"], [], {}).key == "origin"
    assert plan_question(["destination"], [], {}).key == "destination"


@pytest.mark.parametrize(
    "missing,expected",
    [
        (["transport_mode", "travel_date", "passenger_count"], "transport_mode"),
        (["travel_date", "passenger_count"], "travel_date"),
        (["passenger_count"], "passenger_count"),
    ],
)
def test_one_question_at_a_time_in_a_fixed_order(missing, expected):
    assert plan_question(missing, [], {}).key == expected


def test_nothing_outstanding_means_no_question():
    assert plan_question([], [], {}) is None


def test_optional_field_issues_never_trigger_a_question():
    assert plan_question([], [issue("budget"), issue("travel_class")], {}) is None


def test_invalid_mandatory_value_is_asked_again_even_though_a_value_exists():
    assert plan_question([], [issue("travel_date", IssueCode.DATE_IN_PAST)], {}).key == "travel_date"


def test_same_origin_and_destination_asks_for_both():
    q = plan_question([], [issue("destination", IssueCode.SAME_ORIGIN_DESTINATION)], {})
    assert q.key == "origin+destination"


def test_phrasing_escalates_and_never_repeats_back_to_back():
    questions, counts = [], {}
    for _ in range(3):
        q = plan_question(["travel_date"], [], counts)
        questions.append(q)
        counts = {q.key: q.ask_number}  # exactly what the conversation service stores between turns
    assert [q.ask_number for q in questions] == [1, 2, 3]
    assert len({q.text for q in questions}) == 3


def test_phrasing_is_capped_at_the_last_variant():
    q = plan_question(["travel_date"], [], {"travel_date": 50})
    assert q.text == QUESTIONS["travel_date"][-1] and q.ask_number == 51


def test_a_different_question_starts_again_at_its_first_phrasing():
    assert plan_question(["passenger_count"], [], {"travel_date": 4}).ask_number == 1


def test_every_question_has_three_distinct_phrasings():
    assert set(QUESTIONS) == {"origin+destination", "origin", "destination", "transport_mode", "travel_date", "passenger_count"}
    for variants in QUESTIONS.values():
        assert len(variants) == 3 and len(set(variants)) == 3


# ------------------------------------------------------------------ formatting
def test_format_values():
    assert format_value("travel_date", date(2026, 11, 22)) == "Sun 22 Nov 2026"
    assert format_value("travel_date", date(2026, 12, 5)) == "Sat 5 Dec 2026"
    assert format_value("arrival_deadline", time(9, 5)) == "09:05"
    assert format_value("budget", 1500.0) == "₹1,500 per passenger"
    assert format_value("passenger_count", 1) == "1 passenger" and format_value("passenger_count", 3) == "3 passengers"
    assert format_value("travel_class", TravelClass.AC_3_TIER) == "AC 3-tier"
    assert format_value("travel_class", TravelClass.PREMIUM_ECONOMY) == "premium economy"
    assert format_value("special_requirements", ["a", "b"]) == "a, b"


def test_describe_request_full_partial_and_empty():
    full = TravelRequest(
        origin="Jaipur", destination="Delhi", travel_date="2026-11-22", transport_mode="train", passenger_count=2,
        departure_time_preference="early_morning", arrival_deadline="18:00", travel_class="ac_3_tier", budget=1500,
        seat_preference="window", special_requirements=["wheelchair"],
    )
    assert describe_request(full) == (
        "Jaipur → Delhi · train · Sun 22 Nov 2026 · 2 passengers · early morning departure · arrive by 18:00 · "
        "AC 3-tier · budget ₹1,500 per passenger · window seat · requirements: wheelchair"
    )
    assert describe_request(TravelRequest(origin="Jaipur")) == "from Jaipur"
    assert describe_request(TravelRequest(destination="Delhi")) == "to Delhi"
    assert describe_request(TravelRequest()) == ""


# ------------------------------------------------------------------ reply composition
def merged(**fields):
    return merge_travel_request(TravelRequest(), TravelRequest(**fields))


def test_reply_summarizes_progress_then_asks():
    m = merged(origin="Jaipur", destination="Delhi")
    q = plan_question(["transport_mode", "travel_date", "passenger_count"], [], {})
    reply = compose_reply(request=m.request, merge=m, intent=Intent.NEW_TRAVEL_REQUEST, notes=[], question=q)
    assert reply == "So far: Jaipur → Delhi. Would you like to travel by train, bus or flight?"


def test_reply_for_a_complete_request_does_not_claim_a_search_happened():
    m = merged(origin="Jaipur", destination="Delhi", travel_date="2026-11-22", transport_mode="train", passenger_count=2)
    reply = compose_reply(request=m.request, merge=m, intent=Intent.NEW_TRAVEL_REQUEST, notes=[], question=None)
    assert reply.startswith("I have everything I need: Jaipur → Delhi · train · Sun 22 Nov 2026 · 2 passengers.")
    assert "Choose" not in reply


def test_greeting_on_an_empty_request_introduces_the_assistant():
    q = plan_question(list(MANDATORY_FIELDS), [], {})
    reply = compose_reply(request=TravelRequest(), merge=NO_CHANGE, intent=Intent.OTHER, notes=[], question=q)
    assert reply.startswith("Hi! I can help you search for train, bus and flight tickets.") and reply.endswith(q.text)


def test_no_new_details_mid_conversation():
    req = TravelRequest(origin="Jaipur")
    q = plan_question(["destination"], [], {})
    reply = compose_reply(request=req, merge=MergeResult(request=req), intent=Intent.PROVIDE_INFORMATION, notes=[], question=q)
    assert reply.startswith("I didn’t catch any new trip details.") and "So far" not in reply


@pytest.mark.parametrize(
    "intent,text",
    [
        (Intent.CONFIRM_BOOKING, "There’s no booking waiting for confirmation, and nothing has been booked."),
        (Intent.DECLINE_BOOKING, "Okay, nothing has been booked."),
        (Intent.SELECT_OPTION, "There are no travel options to choose from yet."),
        (Intent.PROVIDE_PASSENGER_DETAILS, "I’m not collecting passenger details yet."),
        (Intent.CHECK_BOOKING_STATUS, "You can look up a simulated booking using its booking ID."),
    ],
)
def test_later_phase_intents_get_an_honest_answer_and_never_imply_a_booking(intent, text):
    req = TravelRequest(origin="Jaipur")
    reply = compose_reply(request=req, merge=MergeResult(request=req), intent=intent, notes=[], question=plan_question(["destination"], [], {}))
    assert reply.startswith(text)


def test_confirm_intent_on_a_complete_request_still_says_nothing_was_booked():
    req = TravelRequest(origin="Jaipur", destination="Delhi", travel_date="2026-11-22", transport_mode="train", passenger_count=2)
    reply = compose_reply(request=req, merge=MergeResult(request=req), intent=Intent.CONFIRM_BOOKING, notes=[], question=None)
    assert reply.startswith("There’s no booking waiting for confirmation, and nothing has been booked.")


def test_changes_are_reported_so_nothing_changes_silently():
    req = TravelRequest(origin="Jaipur", destination="Agra", transport_mode="train")
    m = MergeResult(
        request=req,
        changed=[FieldChange(field="destination", old="Delhi", new="Agra")],
        cleared=["budget"],
        dropped=[DroppedField(field="travel_class", value=TravelClass.BUSINESS, reason="not available for train")],
    )
    reply = compose_reply(request=req, merge=m, intent=Intent.UPDATE_TRAVEL_REQUEST, notes=[], question=plan_question(["travel_date", "passenger_count"], [], {}))
    assert "I’ve removed your budget." in reply
    assert "I’ve updated your destination to Agra (it was Delhi)." in reply
    assert "I’ve cleared your class (business) because it’s not available for train." in reply
    assert "So far: Jaipur → Agra · train." in reply and reply.endswith("What date would you like to travel?")


def test_notes_are_included_and_suppress_the_no_new_details_lead():
    req = TravelRequest(origin="Jaipur")
    reply = compose_reply(request=req, merge=MergeResult(request=req), intent=Intent.PROVIDE_INFORMATION, notes=["That date is in the past."], question=plan_question(["destination"], [], {}))
    assert reply.startswith("That date is in the past.") and "didn’t catch" not in reply


def test_notes_without_closing_punctuation_never_run_into_the_next_sentence():
    req = TravelRequest(origin="Jaipur")
    reply = compose_reply(request=req, merge=MergeResult(request=req), intent=Intent.PROVIDE_INFORMATION, notes=["Something went wrong"], question=plan_question(["destination"], [], {}))
    assert reply.startswith("Something went wrong. ")
