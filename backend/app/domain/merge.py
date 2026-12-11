"""Merging newly extracted details into the stored TravelRequest. Pure and deterministic.

Rules:
- Details the user gave earlier are preserved; a newly extracted value overrides (that is how
  corrections work). Re-stating an existing value is a no-op.
- special_requirements accumulate (union); remove them explicitly via `clear`.
- `clear` explicitly empties fields the user retracted. A field set in the same message is not cleared.
- A travel class that doesn't exist for the resulting transport mode is dropped (and reported) instead of
  leaving the request in a contradictory state.
"""
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel

from app.domain.travel import TravelRequest
from app.domain.validation import CLASSES_BY_MODE


class FieldChange(BaseModel):
    field: str
    old: Any
    new: Any


class DroppedField(BaseModel):
    field: str
    value: Any
    reason: str


class MergeResult(BaseModel):
    request: TravelRequest
    added: list[str] = []  # fields that had no value before
    changed: list[FieldChange] = []  # fields whose value was replaced (corrections)
    cleared: list[str] = []  # fields explicitly retracted
    dropped: list[DroppedField] = []  # values removed automatically because they became invalid

    @property
    def any_change(self) -> bool:
        return bool(self.added or self.changed or self.cleared or self.dropped)


def merge_travel_request(
    current: TravelRequest, updates: TravelRequest, clear: Iterable[str] = ()
) -> MergeResult:
    """Return the merged request plus a description of what changed. Does not mutate its inputs."""
    incoming = {k: v for k, v in updates.model_dump().items() if v is not None and v != []}
    to_clear = {f for f in clear if f in TravelRequest.model_fields and f not in incoming}

    data = current.model_dump()
    added: list[str] = []
    changed: list[FieldChange] = []
    cleared: list[str] = []

    for field, new in incoming.items():
        old = data[field]
        if field == "special_requirements":
            known = {r.casefold() for r in old}
            extra = [r for r in new if r.casefold() not in known]
            if not extra:
                continue
            data[field] = [*old, *extra]
            if old:
                changed.append(FieldChange(field=field, old=old, new=data[field]))
            else:
                added.append(field)
        elif old is None:
            data[field] = new
            added.append(field)
        elif old != new:
            data[field] = new
            changed.append(FieldChange(field=field, old=old, new=new))

    for field in TravelRequest.model_fields:  # stable order
        if field in to_clear:
            empty: Any = [] if field == "special_requirements" else None
            if data[field] != empty:
                data[field] = empty
                cleared.append(field)

    merged = TravelRequest(**data)  # re-validates the combined result

    dropped: list[DroppedField] = []
    if merged.transport_mode and merged.travel_class and merged.travel_class not in CLASSES_BY_MODE[merged.transport_mode]:
        dropped.append(
            DroppedField(
                field="travel_class",
                value=merged.travel_class,
                reason=f"not available for {merged.transport_mode.value}",
            )
        )
        merged = merged.model_copy(update={"travel_class": None})
        added = [f for f in added if f != "travel_class"]
        changed = [c for c in changed if c.field != "travel_class"]

    return MergeResult(request=merged, added=added, changed=changed, cleared=cleared, dropped=dropped)
