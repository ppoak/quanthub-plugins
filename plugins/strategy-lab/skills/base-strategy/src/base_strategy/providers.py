"""Provider protocols and reusable source implementations."""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterable, Iterator
from contextlib import closing
from dataclasses import replace
from typing import Any, Protocol, cast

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
        """Yield events in nondecreasing timestamp order, including ties."""


def time_bound(value: Any) -> pd.Timestamp | None:
    if value is None:
        return None
    timestamp = pd.Timestamp(value)
    if not isinstance(timestamp, pd.Timestamp):
        raise ValueError("Time bounds must not be NaT")
    return timestamp


def windowed_events(
    values: Iterable[Event], start: pd.Timestamp | None, end: pd.Timestamp | None
) -> Generator[Event, None, None]:
    """Stop at the first timestamp past the inclusive window and release the reader."""
    iterator = iter(values)
    previous = None
    try:
        for event in iterator:
            if not isinstance(event, Event):
                raise TypeError("Event sources must yield Event values")
            timestamp = event.timestamp
            if previous is not None and timestamp < previous:
                raise ValueError(f"Source timestamp decreased from {previous} to {timestamp}")
            previous = timestamp
            if start is not None and timestamp < start:
                continue
            if end is not None and timestamp > end:
                break
            yield event
    finally:
        close = getattr(iterator, "close", None)
        if close is not None:
            close()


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
        events = windowed_events(self.raw_events(), time_bound(start), time_bound(end))
        with closing(events):
            for event in events:
                if event.source_id and event.source_id != self.source_id:
                    raise ValueError(
                        f"Event source_id {event.source_id!r} does not match {self.source_id!r}"
                    )
                yield event if event.source_id else replace(event, source_id=self.source_id)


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
        if callable(self._values):
            return cast(Callable[[], Iterable[Event]], self._values)()
        return self._values


__all__ = ["BaseEventSource", "EventSource", "IterableEventSource"]
