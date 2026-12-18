"""Single-queue virtual-time event engine."""

from __future__ import annotations

import heapq
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any, TypeAlias

import pandas as pd

from .events import Event
from .handlers import EventHandler, HandlerRegistry
from .journal import EventJournal
from .providers import EventSource
from .recorders import Recorder
from .state import StateStore


@dataclass(slots=True)
class EventContext:
    """Runtime view passed to handlers, reducers, and recorders."""

    engine: "EventEngine"
    now: pd.Timestamp
    event: Event
    state: Any
    services: Mapping[str, Any]

    def emit(self, event: Event) -> Event:
        """Schedule a follow-up event and return its assigned event."""
        return self.engine.schedule(event)

    def create(
        self,
        event_type: str,
        payload: Any = None,
        *,
        timestamp: Any | None = None,
        sequence: int | None = None,
        source_id: str = "",
        event_id: str = "",
        record: bool = False,
    ) -> Event:
        """Create an event at the current virtual time by default."""
        return Event(
            event_type=event_type,
            timestamp=self.now if timestamp is None else timestamp,
            payload=payload,
            sequence=sequence,
            source_id=source_id,
            event_id=event_id,
            record=record,
        )


EventResult: TypeAlias = Event | Iterable[Event] | None


class EventEngine:
    """Deterministic single-queue virtual-time event engine."""

    def __init__(
        self,
        *,
        state: Any = None,
        services: Mapping[str, Any] | None = None,
        journal: EventJournal | None = None,
    ) -> None:
        self.state_store = StateStore(state)
        self.services = dict(services or {})
        self.journal = journal or EventJournal()
        self.now: pd.Timestamp | None = None
        self.registry = HandlerRegistry()
        self._sources: list[EventSource] = []
        self._recorders: list[Recorder] = []
        self._queue: list[tuple[pd.Timestamp, int, int, Event]] = []
        self._used_sequences: dict[pd.Timestamp, set[int]] = {}
        self._next_sequences: dict[pd.Timestamp, int] = {}
        self._queue_counter = 0
        self._running = False
        self._finished = False
        self._processing: Event | None = None

    @property
    def state(self) -> Any:
        return self.state_store.value

    @property
    def queue(self) -> list[tuple[pd.Timestamp, int, int, Event]]:
        """Expose the priority queue for diagnostics and tests."""
        return self._queue

    def add_source(self, source: EventSource) -> EventSource:
        self._ensure_configurable()
        self._sources.append(source)
        return source

    def subscribe(self, event_type: str, handler: EventHandler) -> EventHandler:
        self._ensure_configurable()
        return self.registry.add_handler(str(event_type), handler)

    def add_reducer(self, event_type: str, reducer: Any) -> Any:
        self._ensure_configurable()
        return self.registry.add_reducer(str(event_type), reducer)

    def add_recorder(self, recorder: Recorder) -> Recorder:
        self._ensure_configurable()
        self._recorders.append(recorder)
        return recorder

    def schedule(self, event: Event) -> Event:
        """Put an event into the single priority queue.

        Business priority is exactly ``(timestamp, sequence)``. The queue
        counter only prevents Python from comparing Event payloads.
        """
        timestamp = pd.Timestamp(event.timestamp)
        if self.now is not None and timestamp < self.now:
            raise ValueError("Cannot schedule an event in the past")
        sequence = event.sequence
        if sequence is None:
            sequence = self._next_sequences.get(timestamp, 0)
        processing_sequence = self._processing.sequence if self._processing else None
        if (
            self._processing is not None
            and timestamp == self._processing.timestamp
            and processing_sequence is not None
            and sequence <= processing_sequence
        ):
            raise ValueError(
                "A follow-up event cannot use an earlier sequence at the same timestamp"
            )
        used = self._used_sequences.setdefault(timestamp, set())
        if sequence in used:
            raise ValueError(
                f"Duplicate event sequence at timestamp {timestamp}: {sequence}"
            )
        assigned = replace(event, timestamp=timestamp, sequence=sequence)
        used.add(sequence)
        self._next_sequences[timestamp] = max(
            self._next_sequences.get(timestamp, 0), sequence + 1
        )
        heapq.heappush(self._queue, (timestamp, sequence, self._queue_counter, assigned))
        self._queue_counter += 1
        return assigned

    def run(self, *, start: Any | None = None, end: Any | None = None) -> Any:
        """Prime sources and process the queue until it is empty."""
        if self._running or self._finished:
            raise RuntimeError("EventEngine can only run once")
        start_ts = pd.Timestamp(start) if start is not None else None
        end_ts = pd.Timestamp(end) if end is not None else None
        if start_ts is not None and end_ts is not None and start_ts > end_ts:
            raise ValueError("start must not be later than end")
        for source in self._sources:
            for event in source.events(start=start_ts, end=end_ts):
                timestamp = pd.Timestamp(event.timestamp)
                if start_ts is not None and timestamp < start_ts:
                    continue
                if end_ts is not None and timestamp > end_ts:
                    continue
                self.schedule(event)
        self._running = True
        try:
            while self._queue:
                timestamp, _, _, event = heapq.heappop(self._queue)
                self.now = timestamp
                self._process(event)
        finally:
            self._running = False
            self._finished = True
        return self.state

    def _process(self, event: Event) -> None:
        if event.record and self.journal.contains(event):
            return
        self._processing = event
        try:
            context = EventContext(
                engine=self,
                now=pd.Timestamp(event.timestamp),
                event=event,
                state=self.state,
                services=self.services,
            )
            if event.record:
                for reducer in self.registry.reducers_for(event.event_type):
                    self.state_store.apply(reducer, event, context)
                    context.state = self.state
                if not self.journal.append(event):
                    return
            for recorder in self._recorders:
                recorder.on_event(event, context)
            if event.record:
                for recorder in self._recorders:
                    recorder.on_recorded(event, context)
            for handler in self.registry.handlers_for(event.event_type):
                self._accept_result(handler(event, context))
        finally:
            self._processing = None

    def _accept_result(self, result: EventResult) -> None:
        if result is None:
            return
        if isinstance(result, Event):
            self.schedule(result)
            return
        if isinstance(result, (str, bytes, Mapping)):
            raise TypeError(f"Unsupported handler result: {type(result).__name__}")
        for event in result:
            if not isinstance(event, Event):
                raise TypeError(
                    f"Event handlers may return only Event values, got {type(event).__name__}"
                )
            self.schedule(event)

    def _ensure_configurable(self) -> None:
        if self._running or self._finished:
            raise RuntimeError("EventEngine configuration is closed")


__all__ = ["EventContext", "EventEngine"]
