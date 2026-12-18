"""Current runtime state owned by the event engine."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .events import Event
from .handlers import EventReducer


@dataclass(slots=True)
class StateStore:
    """Mutable state container updated only through registered reducers."""

    value: Any = None

    def apply(self, reducer: EventReducer, event: Event, context: Any) -> Any:
        replacement = reducer(event, context)
        if replacement is not None:
            self.value = replacement
        return self.value


__all__ = ["StateStore"]
