"""Single-queue virtual-time event engine."""

from __future__ import annotations

import heapq
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import ExitStack, closing
from dataclasses import dataclass, replace
from typing import Any, TypeAlias

import pandas as pd

from .event import Event
from .handler import EventHandler, HandlerRegistry
from .journal import EventJournal
from .provider import EventSource, time_bound, windowed_events
from .recorder import Recorder
from .state import StateStore


@dataclass(slots=True)
class EventContext:
    """Runtime view passed to handlers, reducers, and recorders."""

    engine: EventEngine
    now: pd.Timestamp
    event: Event
    state: Any
    services: Mapping[str, Any]

    def emit(self, event: Event) -> Event:
        """Schedule a follow-up; future automatic sequences resolve at dispatch time."""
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
EventFinalizer: TypeAlias = Callable[[pd.Timestamp, "EventEngine"], EventResult]
SourceHeads: TypeAlias = dict[pd.Timestamp, list[tuple[Event, Iterator[Event]]]]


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
        self._finalizers: list[EventFinalizer] = []
        self._queue: list[tuple[pd.Timestamp, int, int, Event]] = []
        self._used_sequences: dict[pd.Timestamp, set[int]] = {}
        self._next_sequences: dict[pd.Timestamp, int] = {}
        self._queue_counter = 0
        self._running = False
        self._finished = False
        self._processing: Event | None = None
        self._finalizing = False
        self.pending: list[Event] = []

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

    def add_finalizer(self, finalizer: EventFinalizer) -> EventFinalizer:
        """Run a generic end-of-timestamp hook after the queue is drained."""
        self._ensure_configurable()
        self._finalizers.append(finalizer)
        return finalizer

    def replay(self, events: Iterable[Event], *, through: Any | None = None) -> None:
        """Rebuild state and projections from ordered facts, without producing new events."""
        self._ensure_configurable()
        if self.now is not None or self._queue:
            raise RuntimeError("Replay requires a fresh engine")
        cutoff = time_bound(through)
        previous = None
        for event in events:
            if not event.record or event.sequence is None:
                raise ValueError("Replay requires recorded events with resolved sequences")
            if cutoff is not None and event.timestamp > cutoff:
                raise ValueError("Journal contains events beyond the replay boundary")
            key = (event.timestamp, event.sequence)
            if previous is not None and key <= previous:
                raise ValueError("Replay events must be in strictly increasing order")
            self.now = event.timestamp
            self._process(event, replay=True)
            previous = key
        if cutoff is not None:
            self.now = cutoff

    def schedule_pending(self, events: Iterable[Event]) -> None:
        """Queue persisted continuation events on a fresh engine."""
        self._ensure_configurable()
        for event in events:
            if self.now is not None and event.timestamp <= self.now:
                raise ValueError("Pending event overlaps the replay boundary")
            self.schedule(event)

    def schedule(self, event: Event) -> Event:
        """Put an event into the single priority queue.

        Future automatic sequences stay unresolved until all inputs at that
        timestamp are known. Only resolved events can be dispatched.
        """
        timestamp = event.timestamp
        if not self._running and self._processing is not None:
            raise RuntimeError("Cannot schedule events while replaying facts")
        if self.now is not None and timestamp < self.now:
            raise ValueError("Cannot schedule an event in the past")
        if self._finished:
            raise RuntimeError("EventEngine has finished")
        sequence = event.sequence
        if self._finalizing and timestamp == self.now:
            if self._processing is not None or (sequence is not None and sequence < self._next_sequences[timestamp]):
                raise ValueError(f"Timestamp {timestamp} is finalized")
        if sequence is None:
            if timestamp != self.now:
                # -1 is a pending assignment, never a business sequence.
                heapq.heappush(self._queue, (timestamp, -1, self._queue_counter, event))
                self._queue_counter += 1
                return event
            sequence = self._next_sequences.get(timestamp, 0)
            event = replace(event, sequence=sequence)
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
        used.add(sequence)
        self._next_sequences[timestamp] = max(
            self._next_sequences.get(timestamp, 0), sequence + 1
        )
        heapq.heappush(self._queue, (timestamp, sequence, self._queue_counter, event))
        self._queue_counter += 1
        return event

    def run(self, *, start: Any | None = None, end: Any | None = None) -> Any:
        """Prime sources and process the queue until it is empty."""
        if self._running or self._finished:
            raise RuntimeError("EventEngine can only run once")
        start_ts, end_ts = time_bound(start), time_bound(end)
        if start_ts is not None and end_ts is not None and start_ts > end_ts:
            raise ValueError("start must not be later than end")
        self._running = True
        try:
            with ExitStack() as readers:
                heads = self._prime_sources(readers, start_ts, end_ts)
                while heads or self._queue:
                    timestamp = min(heads) if heads else self._queue[0][0]
                    if self._queue and self._queue[0][0] < timestamp:
                        timestamp = self._queue[0][0]
                    if end_ts is not None and timestamp > end_ts:
                        self.pending = [item[3] for item in sorted(self._queue, key=lambda item: item[2])]
                        self.pending.extend(self._pending_from_heads(heads))
                        break
                    if self.now is not None and timestamp <= self.now:
                        raise ValueError(f"Input overlaps restored journal: {timestamp}")
                    self.now = timestamp
                    if timestamp in heads:
                        self._read_timestamp(timestamp, heads)
                    while self._queue and self._queue[0][:2] == (timestamp, -1):
                        self.schedule(heapq.heappop(self._queue)[3])
                    self._drain(timestamp)
                    self._finalizing = True
                    for finalizer in self._finalizers:
                        self._accept_result(finalizer(timestamp, self))
                    self._drain(timestamp)
                    self._finalizing = False
                    del self._used_sequences[timestamp], self._next_sequences[timestamp]
        finally:
            self._queue.clear()
            self._used_sequences.clear()
            self._next_sequences.clear()
            self._running = False
            self._finalizing = False
            self._finished = True
        return self.state

    def _drain(self, timestamp: pd.Timestamp) -> None:
        while self._queue and self._queue[0][0] == timestamp:
            self._process(heapq.heappop(self._queue)[3])

    def _prime_sources(
        self, readers: ExitStack, start: pd.Timestamp | None, end: pd.Timestamp | None
    ) -> SourceHeads:
        heads: SourceHeads = {}
        for source in self._sources:
            # Keep the first event beyond ``end`` available so a bounded run
            # can expose a deterministic continuation boundary in ``pending``.
            values = source.events(start=start, end=None)
            stream = readers.enter_context(closing(windowed_events(values, start, None)))
            first = next(stream, None)
            if first is not None:
                heads.setdefault(first.timestamp, []).append((first, stream))
        return heads

    @staticmethod
    def _pending_from_heads(heads: SourceHeads) -> list[Event]:
        pending: list[Event] = []
        for timestamp in sorted(heads):
            for first, stream in heads[timestamp]:
                pending.append(first)
                pending.extend(stream)
        return pending

    def _read_timestamp(self, timestamp: pd.Timestamp, heads: SourceHeads) -> None:
        """Reserve explicit keys before assigning automatic ones or running handlers."""
        automatic: list[Event] = []
        for event, stream in heads.pop(timestamp):
            has_automatic = bool(automatic)
            while event.timestamp == timestamp:
                if event.sequence is not None:
                    self.schedule(event)
                elif has_automatic:
                    raise ValueError(f"Multiple sources at {timestamp} need explicit sequences")
                else:
                    automatic.append(event)
                following = next(stream, None)
                if following is None:
                    break
                event = following
            else:
                heads.setdefault(event.timestamp, []).append((event, stream))
        for event in automatic:
            self.schedule(event)

    def _process(self, event: Event, *, replay: bool = False) -> None:
        self._processing = event
        try:
            context = EventContext(
                engine=self,
                now=event.timestamp,
                event=event,
                state=self.state,
                services=self.services,
            )
            if event.record:
                duplicate = self.journal.contains(event)
                if duplicate and not replay:
                    return
                for reducer in self.registry.reducers_for(event.event_type):
                    self.state_store.apply(reducer, event, context)
                    context.state = self.state
                if not duplicate:
                    self.journal.append(event)
            for recorder in self._recorders:
                recorder.on_event(event, context)
            if event.record:
                for recorder in self._recorders:
                    recorder.on_recorded(event, context)
            if not replay:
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
