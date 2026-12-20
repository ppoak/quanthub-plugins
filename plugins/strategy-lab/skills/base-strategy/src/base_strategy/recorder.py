"""Result projections that observe runtime events."""

from __future__ import annotations

from .event import Event


class Recorder:
    """Project processed and recorded events without owning runtime state."""

    def on_event(self, event: Event, context: object) -> None:
        """Observe every processed event."""
        return None

    def on_recorded(self, event: Event, context: object) -> None:
        """Observe events accepted into the journal."""
        return None


__all__ = ["Recorder"]
