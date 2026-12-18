"""Provider protocols and reusable source implementations."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace
from typing import Protocol

import pandas as pd

from .events import Event


class EventSource(Protocol):
    """Provider of events for one backtest input stream."""

    source_id: str

    def events(
        self,
        *,
        start: pd.Timestamp | None = None,
        end: pd.Timestamp | None = None,
    ) -> Iterable[Event]:
        """Yield events; the engine applies the time window."""


class BaseEventSource:
    """Reusable source base with stable identity and time-window filtering."""

    def __init__(self, source_id: str) -> None:
        if not source_id:
            raise ValueError("source_id must not be empty")
        self.source_id = source_id

    def raw_events(self) -> Iterable[Event]:
        """Return the source's raw events."""
        raise NotImplementedError

    def events(
        self,
        *,
        start: pd.Timestamp | None = None,
        end: pd.Timestamp | None = None,
    ) -> Iterator[Event]:
        """Yield source events within the requested time window."""
        start_ts = pd.Timestamp(start) if start is not None else None
        end_ts = pd.Timestamp(end) if end is not None else None
        for event in self.raw_events():
            timestamp = pd.Timestamp(event.timestamp)
            if start_ts is not None and timestamp < start_ts:
                continue
            if end_ts is not None and timestamp > end_ts:
                continue
            if event.source_id and event.source_id != self.source_id:
                raise ValueError(
                    f"Event source_id {event.source_id!r} does not match {self.source_id!r}"
                )
            yield replace(event, source_id=self.source_id)


class IterableEventSource(BaseEventSource):
    """Adapt an iterable or callable returning events to ``EventSource``."""

    def __init__(
        self,
        values: Iterable[Event] | Callable[[], Iterable[Event]],
        *,
        source_id: str = "iterable",
    ) -> None:
        super().__init__(source_id)
        self._values = values

    def raw_events(self) -> Iterable[Event]:
        return self._values() if callable(self._values) else self._values


__all__ = ["BaseEventSource", "EventSource", "IterableEventSource"]
