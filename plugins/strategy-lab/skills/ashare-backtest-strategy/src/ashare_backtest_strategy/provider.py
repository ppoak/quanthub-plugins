"""A-share event providers and external-input validation."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

import pandas as pd
from base_strategy import BaseEventSource, Event, EventSource
from base_strategy.provider import windowed_events

from .action import ActionPlan
from .model import CashDividend, CashFlow, MarketBar, StockSplit

_RESERVED = {
    "MARKET_BAR", "MATCH_BAR", "STRATEGY_BAR", "CLOSE_BAR", "VALUATION", "SNAPSHOT", "EXECUTION",
    "ORDER_ACCEPTED", "ORDER_REJECTED", "ORDER_STATUS",
    "ENTITLEMENT", "EX_RIGHT", "ACTION_SETTLED",
}
_RECORDABLE = {
    "REGISTER_ACTION": ActionPlan,
    "CASH_FLOW": CashFlow,
    "CASH_DIVIDEND": CashDividend,
    "STOCK_SPLIT": StockSplit,
}


def validate_input(event: Event, *, strategy: bool = False) -> None:
    if not isinstance(event, Event):
        raise TypeError("A-share callbacks and providers must yield Event values")
    intent = event.event_type in {"ORDER_INTENT", "CANCEL_INTENT"}
    if event.event_type in _RESERVED or (intent and not strategy) or (event.event_type == "REGISTER_ACTION" and strategy):
        raise ValueError(f"Event type is reserved: {event.event_type}")
    if strategy and event.record:
        raise ValueError("Strategy callbacks cannot emit recorded facts")
    if event.record != (event.event_type in _RECORDABLE):
        raise ValueError(f"Invalid confirmation flag for input: {event.event_type}")
    expected = _RECORDABLE.get(event.event_type)
    if expected is not None and not isinstance(event.payload, expected):
        raise TypeError(f"Unexpected payload for {event.event_type}")
    if event.event_type == "REGISTER_ACTION":
        if event.timestamp != event.payload.record_at:
            raise ValueError("Action registration timestamp must match record_at")
        return
    if event.record and event.event_id.startswith(("order:", "execution:", "status:", "valuation:", "snapshot:")):
        raise ValueError(f"Event ID is reserved: {event.event_id}")


def _validate_event_stream(values: Iterable[Event]) -> Iterator[Event]:
    previous = None
    for event in values:
        validate_input(event)
        if previous is not None and event.timestamp < previous:
            raise ValueError("External events must be ordered by timestamp")
        previous = event.timestamp
        yield event


class MarketBarProvider(BaseEventSource):
    def __init__(self, bars: Iterable[tuple[Any, Any]], *, source_id: str = "market") -> None:
        super().__init__(source_id)
        self._bars = bars

    def raw_events(self) -> Iterator[Event]:
        previous = None
        for timestamp, bar in self._bars:
            payload = MarketBar(timestamp, bar)
            if previous is not None and payload.timestamp <= previous:
                raise ValueError(f"Duplicate or decreasing market timestamp: {timestamp}")
            previous = payload.timestamp
            if not isinstance(bar, pd.DataFrame):
                raise TypeError("Market bar must be a pandas DataFrame")
            normalized_index = bar.index.map(str)
            if not normalized_index.is_unique:
                raise ValueError("Duplicate security codes in market bar")
            normalized_bar = bar.copy()
            normalized_bar.index = normalized_index
            yield Event(
                "MARKET_BAR", payload.timestamp, MarketBar(payload.timestamp, normalized_bar),
                sequence=0, source_id=self.source_id,
            )


class AShareInput:
    """Validate external events without rewriting their provider identity."""

    def __init__(self, source: EventSource | Iterable[Event], *, source_id: str = "external") -> None:
        self.source_id = getattr(source, "source_id", source_id)
        self.source = source

    def events(self, *, start: pd.Timestamp | None = None, end: pd.Timestamp | None = None) -> Iterator[Event]:
        read = getattr(self.source, "events", None)
        values = read(start=start, end=end) if read is not None else self.source
        yield from _validate_event_stream(windowed_events(values, start, end))


def cash_flow_event(timestamp: Any, flow: CashFlow, *, sequence: int | None = None, source_id: str = "cash_flow") -> Event:
    return Event("CASH_FLOW", timestamp, flow, sequence=sequence, source_id=source_id, event_id=f"cash_flow:{flow.flow_id}", record=True)


def cash_dividend_event(timestamp: Any, action: CashDividend, *, sequence: int | None = None, source_id: str = "corporate_action") -> Event:
    identity = action.action_id or pd.Timestamp(timestamp).isoformat()
    return Event("CASH_DIVIDEND", timestamp, action, sequence=sequence, source_id=source_id, event_id=f"dividend:{action.code}:{identity}", record=True)


def stock_split_event(timestamp: Any, action: StockSplit, *, sequence: int | None = None, source_id: str = "corporate_action") -> Event:
    identity = action.action_id or pd.Timestamp(timestamp).isoformat()
    return Event("STOCK_SPLIT", timestamp, action, sequence=sequence, source_id=source_id, event_id=f"split:{action.code}:{identity}", record=True)


__all__ = [
    "AShareInput",
    "MarketBarProvider",
    "cash_dividend_event",
    "cash_flow_event",
    "stock_split_event",
]
