"""Idempotent journal for recorded runtime events."""

from __future__ import annotations

from dataclasses import dataclass, field

from .events import Event


@dataclass(slots=True)
class EventJournal:
    """In-memory journal of recorded events keyed by event ID."""

    events: list[Event] = field(default_factory=list)
    _event_ids: set[str] = field(default_factory=set, repr=False)

    def contains(self, event: Event) -> bool:
        return bool(event.event_id and event.event_id in self._event_ids)

    def append(self, event: Event) -> bool:
        if self.contains(event):
            return False
        self._event_ids.add(event.event_id)
        self.events.append(event)
        return True


__all__ = ["EventJournal"]
