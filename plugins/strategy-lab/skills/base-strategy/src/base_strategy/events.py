"""Single-queue event runtime for strategy backtests."""

from __future__ import annotations

import heapq
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, TypeAlias

import pandas as pd


@dataclass(frozen=True, slots=True)
class Event:
    """One item in the simulation queue.

    ``sequence`` orders events sharing the same physical timestamp.  Leave it
    as ``None`` when the engine may append the event after already scheduled
    events at that timestamp.
    """

    event_type: str
    timestamp: Any
    payload: Any = None
    sequence: int | None = None
    source_id: str = ""
    event_id: str = ""
    record: bool = False

    def __post_init__(self) -> None:
        timestamp = pd.Timestamp(self.timestamp)
        if not self.event_type:
            raise ValueError("event_type must not be empty")
        if self.sequence is not None and self.sequence < 0:
            raise ValueError("sequence must be non-negative")
        if self.record and not self.event_id:
            raise ValueError("recorded events require event_id")
        object.__setattr__(self, "timestamp", timestamp)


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


class EventHandler(Protocol):
    """Handle one event and optionally return follow-up events."""

    def __call__(self, event: Event, context: "EventContext") -> Any:
        """Return one Event, an iterable of Events, or None."""


class EventReducer(Protocol):
    """Apply one recorded event to the engine-owned state."""

    def __call__(self, event: Event, context: "EventContext") -> Any:
        """Mutate the state or return a replacement state."""


class Recorder:
    """Project processed and recorded events without owning runtime state."""

    def on_event(self, event: Event, context: "EventContext") -> None:
        """Observe every processed event."""
        return None

    def on_recorded(self, event: Event, context: "EventContext") -> None:
        """Observe events accepted into the journal."""
        return None


@dataclass(slots=True)
class EventJournal:
    """In-memory journal of recorded events with idempotent event IDs."""

    events: list[Event] = field(default_factory=list)
    _event_ids: set[str] = field(default_factory=set, repr=False)

    def contains(self, event: Event) -> bool:
        """Return whether a non-empty event ID has already been recorded."""
        return bool(event.event_id and event.event_id in self._event_ids)

    def append(self, event: Event) -> bool:
        """Append one event unless its non-empty ID was already recorded."""
        if self.contains(event):
            return False
        if event.event_id:
            self._event_ids.add(event.event_id)
        self.events.append(event)
        return True


@dataclass(slots=True)
class StateStore:
    """Current state updated by reducers."""

    value: Any = None

    def apply(self, reducer: EventReducer, event: Event, context: "EventContext") -> Any:
        replacement = reducer(event, context)
        if replacement is not None:
            self.value = replacement
        return self.value


@dataclass(slots=True)
class EventContext:
    """Read-only runtime view passed to handlers, reducers, and recorders."""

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


class IterableEventSource:
    """Adapt an iterable or callable returning events to ``EventSource``."""

    def __init__(
        self,
        values: Iterable[Event] | Callable[[], Iterable[Event]],
        *,
        source_id: str = "iterable",
    ) -> None:
        self._values = values
        self.source_id = source_id

    def events(
        self,
        *,
        start: pd.Timestamp | None = None,
        end: pd.Timestamp | None = None,
    ) -> Iterator[Event]:
        values = self._values() if callable(self._values) else self._values
        for event in values:
            timestamp = pd.Timestamp(event.timestamp)
            if start is not None and timestamp < start:
                continue
            if end is not None and timestamp > end:
                continue
            if not event.source_id:
                event = replace(event, source_id=self.source_id)
            yield event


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
        self._sources: list[EventSource] = []
        self._handlers: dict[str, list[EventHandler]] = defaultdict(list)
        self._reducers: dict[str, list[EventReducer]] = defaultdict(list)
        self._recorders: list[Recorder] = []
        self._queue: list[tuple[pd.Timestamp, int, int, Event]] = []
        self._used_sequences: dict[pd.Timestamp, set[int]] = defaultdict(set)
        self._next_sequences: dict[pd.Timestamp, int] = defaultdict(int)
        self._queue_counter = 0
        self._running = False
        self._finished = False
        self._processing: Event | None = None

    @property
    def state(self) -> Any:
        """Return the current state value."""
        return self.state_store.value

    def add_source(self, source: EventSource) -> EventSource:
        """Register one input provider before the run starts."""
        self._ensure_configurable()
        self._sources.append(source)
        return source

    def subscribe(self, event_type: str, handler: EventHandler) -> EventHandler:
        """Register a handler for one event type."""
        self._ensure_configurable()
        self._handlers[str(event_type)].append(handler)
        return handler

    def add_reducer(self, event_type: str, reducer: EventReducer) -> EventReducer:
        """Register a reducer for recorded events of one type."""
        self._ensure_configurable()
        self._reducers[str(event_type)].append(reducer)
        return reducer

    def add_recorder(self, recorder: Recorder) -> Recorder:
        """Register a result projection."""
        self._ensure_configurable()
        self._recorders.append(recorder)
        return recorder

    def schedule(self, event: Event) -> Event:
        """Put an event into the single priority queue.

        The queue priority is exactly ``(timestamp, sequence)``.  The third
        tuple value only prevents Python from comparing Event payloads; it is
        never used to decide business order because duplicate keys are rejected.
        """
        timestamp = pd.Timestamp(event.timestamp)
        if self.now is not None and timestamp < self.now:
            raise ValueError("Cannot schedule an event in the past")
        sequence = event.sequence
        if sequence is None:
            sequence = self._next_sequences[timestamp]
        if (
            self._processing is not None
            and timestamp == self._processing.timestamp
            and sequence <= (self._processing.sequence or 0)
        ):
            raise ValueError(
                "A follow-up event cannot use an earlier sequence at the same timestamp"
            )
        if sequence in self._used_sequences[timestamp]:
            raise ValueError(
                f"Duplicate event sequence at timestamp {timestamp}: {sequence}"
            )
        assigned = replace(event, timestamp=timestamp, sequence=sequence)
        self._used_sequences[timestamp].add(sequence)
        self._next_sequences[timestamp] = max(self._next_sequences[timestamp], sequence + 1)
        heapq.heappush(self._queue, (timestamp, sequence, self._queue_counter, assigned))
        self._queue_counter += 1
        return assigned

    def run(self, *, start: Any | None = None, end: Any | None = None) -> Any:
        """Prime all sources and process the queue until it is empty."""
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
                for reducer in tuple(self._reducers.get(event.event_type, ())):
                    self.state_store.apply(reducer, event, context)
                    context.state = self.state
                if not self.journal.append(event):
                    return
            for recorder in self._recorders:
                recorder.on_event(event, context)
            if event.record:
                for recorder in self._recorders:
                    recorder.on_recorded(event, context)
            for handler in tuple(self._handlers.get(event.event_type, ())):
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


__all__ = [
    "Event", "EventContext", "EventEngine", "EventHandler", "EventJournal",
    "EventReducer", "EventSource", "IterableEventSource", "Recorder", "StateStore",
]
