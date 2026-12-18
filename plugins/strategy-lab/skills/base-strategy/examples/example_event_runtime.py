"""Behavioral tests for the rebuilt event-driven base runtime."""

from __future__ import annotations

import unittest
from dataclasses import dataclass, field

import pandas as pd

from base_strategy import Event, EventEngine, EventJournal, IterableEventSource, Recorder


@dataclass
class State:
    value: int = 0


@dataclass
class RecordingProjection(Recorder):
    events: list[tuple[str, int | None]] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)

    def on_event(self, event, context) -> None:
        self.events.append((event.event_type, event.sequence))

    def on_recorded(self, event, context) -> None:
        self.facts.append(event.event_id)


class RuntimeExample(unittest.TestCase):
    def test_event_handler_emits_fact_event_and_reducer_updates_state(self) -> None:
        state = State()
        recorder = RecordingProjection()
        engine = EventEngine(state=state)

        engine.subscribe(
            "market.bar",
            lambda event, context: Event(
                event_type="account.changed",
                timestamp=event.timestamp,
                payload=event.payload,
                event_id=f"fact-{event.event_id}",
                record=True,
            ),
        )
        engine.add_reducer(
            "account.changed",
            lambda event, context: setattr(
                context.state,
                "value",
                context.state.value + int(event.payload),
            ),
        )
        engine.add_recorder(recorder)
        engine.add_source(
            IterableEventSource(
                [
                    Event("market.bar", "2026-01-05", payload=1, event_id="bar-1"),
                    Event("market.bar", "2026-01-06", payload=2, event_id="bar-2"),
                ],
                source_id="market",
            )
        )

        result = engine.run()

        self.assertIs(result, state)
        self.assertEqual(state.value, 3)
        self.assertEqual(recorder.facts, ["fact-bar-1", "fact-bar-2"])
        self.assertEqual([fact.event_type for fact in engine.journal.events], ["account.changed"] * 2)
        self.assertEqual([sequence for _, sequence in recorder.events], [0, 1, 0, 1])

    def test_same_timestamp_is_ordered_only_by_sequence(self) -> None:
        observed: list[str] = []
        engine = EventEngine()
        engine.subscribe("ordered", lambda event, context: observed.append(event.event_id))
        engine.add_source(
            IterableEventSource(
                [
                    Event("ordered", "2026-01-05", sequence=20, event_id="second"),
                    Event("ordered", "2026-01-05", sequence=10, event_id="first"),
                ],
                source_id="ordered",
            )
        )

        engine.run()

        self.assertEqual(observed, ["first", "second"])

    def test_handler_outputs_are_assigned_sequence_after_existing_events(self) -> None:
        observed: list[str] = []
        engine = EventEngine()
        engine.subscribe("parent", self._emit_child)
        engine.subscribe("parent", lambda event, context: observed.append(event.event_id))
        engine.subscribe("sibling", lambda event, context: observed.append(event.event_id))
        engine.subscribe("child", lambda event, context: observed.append(event.event_id))
        engine.add_source(
            IterableEventSource(
                [
                    Event("parent", "2026-01-05", sequence=10, event_id="parent"),
                    Event("sibling", "2026-01-05", sequence=20, event_id="sibling"),
                ],
                source_id="events",
            )
        )

        engine.run()

        self.assertEqual(observed, ["parent", "sibling", "child"])

    @staticmethod
    def _emit_child(event, context):
        return Event(
            event_type="child",
            timestamp=event.timestamp,
            event_id="child",
        )

    def test_duplicate_recorded_event_id_is_idempotent(self) -> None:
        state = State()
        journal = EventJournal()
        engine = EventEngine(state=state, journal=journal)
        engine.add_reducer(
            "account.changed",
            lambda event, context: setattr(
                context.state,
                "value",
                context.state.value + 1,
            ),
        )
        engine.add_source(
            IterableEventSource(
                [
                    Event("account.changed", "2026-01-05", event_id="same", record=True),
                    Event("account.changed", "2026-01-05", event_id="same", record=True),
                ],
                source_id="replay",
            )
        )

        engine.run()

        self.assertEqual(state.value, 1)
        self.assertEqual(len(journal.events), 1)

    def test_invalid_sequence_and_past_event_are_rejected(self) -> None:
        engine = EventEngine()
        engine.schedule(Event("now", "2026-01-05", sequence=1))
        with self.assertRaises(ValueError):
            engine.schedule(Event("duplicate", "2026-01-05", sequence=1))

        engine.run()
        with self.assertRaises(ValueError):
            engine.schedule(Event("past", "2026-01-04"))

    def test_handler_cannot_schedule_a_past_sequence_at_same_timestamp(self) -> None:
        engine = EventEngine()
        engine.subscribe(
            "parent",
            lambda event, context: Event(
                "child",
                event.timestamp,
                sequence=event.sequence - 1,
            ),
        )
        engine.add_source(
            IterableEventSource(
                [Event("parent", "2026-01-05", sequence=10)],
                source_id="events",
            )
        )

        with self.assertRaisesRegex(ValueError, "earlier sequence"):
            engine.run()


if __name__ == "__main__":
    unittest.main()
