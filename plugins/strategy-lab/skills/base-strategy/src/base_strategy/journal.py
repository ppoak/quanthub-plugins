"""Idempotent journal for recorded runtime events."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields, is_dataclass
from typing import Any

from .event import Event


@dataclass(slots=True)
class EventJournal:
    """In-memory journal of recorded events keyed by event ID."""

    events: list[Event] = field(default_factory=list)
    _events_by_id: dict[str, Event] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        self.events = list(self.events)
        for event in self.events:
            if not event.record or event.event_id in self._events_by_id:
                raise ValueError(f"Invalid or duplicate journal event: {event.event_id}")
            self._events_by_id[event.event_id] = event

    def contains(self, event: Event) -> bool:
        prior = self._events_by_id.get(event.event_id)
        if prior is None:
            return False
        if not _same_fact(prior, event):
            raise ValueError(f"Conflicting journal event: {event.event_id}")
        return True

    def append(self, event: Event) -> bool:
        if not event.record:
            raise ValueError("Only recorded events belong in the journal")
        if self.contains(event):
            return False
        self._events_by_id[event.event_id] = event
        self.events.append(event)
        return True


def _same_fact(left: Event, right: Event) -> bool:
    """Compare recorded facts while allowing a replay to resolve sequence again."""
    return (
        left.event_type == right.event_type
        and left.timestamp == right.timestamp
        and left.source_id == right.source_id
        and left.record == right.record
        and _same_value(left.payload, right.payload)
    )


def _same_value(left: Any, right: Any) -> bool:
    if left is right:
        return True
    if type(left) is not type(right):
        return False
    if is_dataclass(left):
        return all(_same_value(getattr(left, item.name), getattr(right, item.name)) for item in fields(left))
    if isinstance(left, Mapping):
        return left.keys() == right.keys() and all(_same_value(left[key], right[key]) for key in left)
    if isinstance(left, Sequence) and not isinstance(left, (str, bytes, bytearray)):
        return len(left) == len(right) and all(_same_value(a, b) for a, b in zip(left, right, strict=True))
    try:
        result = left == right
    except Exception:
        return False
    return result if isinstance(result, bool) else bool(result)


__all__ = ["EventJournal"]
