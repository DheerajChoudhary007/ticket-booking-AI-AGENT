"""Deterministic clarification: decide the single next question to ask. No LLM involved, so it is
predictable and testable. Questions are asked ONLY for mandatory fields that are missing or invalid;
optional preferences are never asked about.

To avoid repeating ourselves, each question has three phrasings: plain, then with examples, then a
"send it in one message" fallback. The phrasing advances each time the same question is asked again in a row.
"""
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from app.domain.issues import FieldIssue, IssueCode
from app.domain.travel import MAX_PASSENGERS

# One question at a time. Origin and destination are asked together because they belong to one thought.
_UNITS: tuple[tuple[str, ...], ...] = (
    ("origin", "destination"),
    ("transport_mode",),
    ("travel_date",),
    ("passenger_count",),
)

QUESTIONS: dict[str, tuple[str, str, str]] = {
    "origin+destination": (
        "Where are you travelling from, and where to?",
        "I still need your starting point and your destination, for example “Jaipur to Delhi”.",
        "You can send everything in one message, for example: “Train from Jaipur to Delhi tomorrow for 2 people”. "
        "Which two cities are you travelling between?",
    ),
    "origin": (
        "Which city are you travelling from?",
        "I still need your starting point. Which city are you leaving from?",
        "Just the name of the city you’re leaving from is enough, for example “Jaipur”.",
    ),
    "destination": (
        "Where would you like to travel to?",
        "I still need your destination. Which city are you heading to?",
        "Just the name of the city you’re going to is enough, for example “Delhi”.",
    ),
    "transport_mode": (
        "Would you like to travel by train, bus or flight?",
        "I still need the mode of transport. Please choose train, bus or flight.",
        "Please reply with one word: train, bus or flight.",
    ),
    "travel_date": (
        "What date would you like to travel?",
        "I still need the travel date. You can say, for example, “tomorrow” or “5 December”.",
        "Please give the date as a day and a month, for example “5 December”.",
    ),
    "passenger_count": (
        "How many passengers will be travelling?",
        f"I still need the number of passengers (1 to {MAX_PASSENGERS} in total).",
        f"Please reply with just a number between 1 and {MAX_PASSENGERS}, for example “2”.",
    ),
}


@dataclass(frozen=True)
class Question:
    key: str  # e.g. "travel_date" or "origin+destination"
    fields: tuple[str, ...]  # the fields this question is about
    text: str
    ask_number: int  # how many times in a row this exact question has now been asked


def plan_question(
    missing: Sequence[str], blocking: Sequence[FieldIssue], ask_counts: Mapping[str, int]
) -> Question | None:
    """The next question, or None when nothing mandatory is outstanding (the request is complete)."""
    outstanding = set(missing) | {issue.field for issue in blocking}
    if any(issue.code is IssueCode.SAME_ORIGIN_DESTINATION for issue in blocking):
        outstanding |= {"origin", "destination"}  # we can't tell which of the two is wrong

    for unit in _UNITS:
        fields = tuple(f for f in unit if f in outstanding)
        if not fields:
            continue
        key = "+".join(fields)
        ask_number = ask_counts.get(key, 0) + 1
        variants = QUESTIONS[key]
        return Question(key, fields, variants[min(ask_number, len(variants)) - 1], ask_number)
    return None
