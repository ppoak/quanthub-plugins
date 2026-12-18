"""Handler and reducer protocols with reusable dispatch registries."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from typing import Any, Protocol

from .events import Event


class EventContextLike(Protocol):
    """Minimum context surface needed by handlers and reducers."""

    state: Any


class EventHandler(Protocol):
    """Handle one event and optionally return follow-up events."""

    def __call__(self, event: Event, context: EventContextLike) -> Any:
        """Return one Event, an iterable of Events, or None."""


class EventReducer(Protocol):
    """Apply one recorded event to engine-owned state."""

    def __call__(self, event: Event, context: EventContextLike) -> Any:
        """Mutate the state or return a replacement state."""


class BaseEventHandler:
    """Reusable handler base with a declared event type."""

    event_type: str

    def __init__(self, event_type: str) -> None:
        if not event_type:
            raise ValueError("event_type must not be empty")
        self.event_type = event_type

    def __call__(self, event: Event, context: EventContextLike) -> Any:
        if event.event_type != self.event_type:
            raise ValueError(
                f"Handler expected {self.event_type!r}, got {event.event_type!r}"
            )
        return self.handle(event, context)

    def handle(self, event: Event, context: EventContextLike) -> Any:
        """Handle one event."""
        raise NotImplementedError


class BaseEventReducer:
    """Reusable reducer base with a declared recorded event type."""

    event_type: str

    def __init__(self, event_type: str) -> None:
        if not event_type:
            raise ValueError("event_type must not be empty")
        self.event_type = event_type

    def __call__(self, event: Event, context: EventContextLike) -> Any:
        if event.event_type != self.event_type:
            raise ValueError(
                f"Reducer expected {self.event_type!r}, got {event.event_type!r}"
            )
        return self.reduce(event, context)

    def reduce(self, event: Event, context: EventContextLike) -> Any:
        """Apply one recorded event."""
        raise NotImplementedError


class HandlerRegistry:
    """Map event types to ordered handlers and reducers."""

    def __init__(self) -> None:
        self.handlers: dict[str, list[EventHandler]] = defaultdict(list)
        self.reducers: dict[str, list[EventReducer]] = defaultdict(list)

    def add_handler(self, event_type: str, handler: EventHandler) -> EventHandler:
        self.handlers[event_type].append(handler)
        return handler

    def add_reducer(self, event_type: str, reducer: EventReducer) -> EventReducer:
        self.reducers[event_type].append(reducer)
        return reducer

    def handlers_for(self, event_type: str) -> tuple[EventHandler, ...]:
        return tuple(self.handlers.get(event_type, ()))

    def reducers_for(self, event_type: str) -> tuple[EventReducer, ...]:
        return tuple(self.reducers.get(event_type, ()))


__all__ = [
    "BaseEventHandler",
    "BaseEventReducer",
    "EventHandler",
    "EventReducer",
    "HandlerRegistry",
]
