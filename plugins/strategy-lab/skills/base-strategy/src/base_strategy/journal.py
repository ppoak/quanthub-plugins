"""Idempotent journal for recorded runtime events."""

from __future__ import annotations

from dataclasses import dataclass, field

from .event import Event


@dataclass(slots=True)
class EventJournal:
    """In-memory journal of recorded events keyed by event ID."""

    events: list[Event] = field(default_factory=list)
    _event_ids: set[str] = field(default_factory=set, init=False, repr=False)

    def __post_init__(self) -> None:
        self.events = list(self.events)
        for event in self.events:
            if not event.record or self.contains(event):
                raise ValueError(f"Invalid or duplicate journal event: {event.event_id}")
            self._event_ids.add(event.event_id)

    def contains(self, event: Event) -> bool:
        return bool(event.event_id and event.event_id in self._event_ids)

    def append(self, event: Event) -> bool:
        if not event.record:
            raise ValueError("Only recorded events belong in the journal")
        if self.contains(event):
            return False
        self._event_ids.add(event.event_id)
        self.events.append(event)
        return True


__all__ = ["EventJournal"]
