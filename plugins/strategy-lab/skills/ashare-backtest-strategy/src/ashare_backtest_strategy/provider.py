"""A-share event providers and event constructors."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

import pandas as pd
from base_strategy import BaseEventSource, Event

from .action import ActionPlan
from .model import CashDividend, CashFlow, MarketBar, StockSplit


def validate_input(event: Event) -> None:
    """Keep market sequencing and exchange confirmations private to the backend."""
    if not isinstance(event, Event):
        raise TypeError("A-share event providers must yield Event values")
    if event.event_type in {
        "MARKET_BAR", "MATCH_BAR", "STRATEGY_BAR", "CLOSE_BAR", "VALUATION", "SNAPSHOT",
        "ORDER_ACCEPTED", "ORDER_REJECTED", "ORDER_STATUS", "EXECUTION",
        "ENTITLEMENT", "EX_RIGHT", "ACTION_SETTLED",
    }:
        raise ValueError(f"Event type is reserved: {event.event_type}")
    if event.record != (event.event_type in {"CASH_FLOW", "CASH_DIVIDEND", "STOCK_SPLIT"}):
        raise ValueError(f"Invalid confirmation flag for input: {event.event_type}")
    if event.record and event.event_id.startswith(("order:", "status:", "execution:", "valuation:", "snapshot:", "action:")):
        raise ValueError(f"Event ID is reserved: {event.event_id}")
    expected = {"CASH_DIVIDEND": CashDividend, "STOCK_SPLIT": StockSplit,
                "REGISTER_ACTION": ActionPlan, "CASH_FLOW": CashFlow}.get(event.event_type)
    if expected is not None and not isinstance(event.payload, expected):
        raise TypeError(f"Unexpected payload for {event.event_type}")


class MarketBarProvider(BaseEventSource):
    """Lazily convert ordered date/bar pairs into one shared engine stream."""

    def __init__(self, bars: Iterable[tuple[Any, Any]], *, source_id: str = "market") -> None:
        super().__init__(source_id)
        self._bars = bars

    def raw_events(self) -> Iterator[Event]:
        previous = None
        for timestamp, bar in self._bars:
            payload = MarketBar(timestamp, bar)
            if payload.timestamp == previous:
                raise ValueError(f"Duplicate market timestamp: {timestamp}")
            previous = payload.timestamp
            if not bar.index.is_unique:
                raise ValueError("Duplicate security codes in market bar")
            yield Event(
                "MARKET_BAR",
                payload.timestamp,
                payload,
                sequence=0,
                source_id=self.source_id,
            )


class IterableAshareProvider:
    """Wrap external A-share events without materializing them."""

    def __init__(self, values: Iterable[Event], *, source_id: str = "external") -> None:
        self.source_id = source_id
        self._values = values

    def events(self, *, start: Any = None, end: Any = None) -> Iterable[Event]:
        for event in self._values:
            if not isinstance(event, Event):
                raise TypeError("A-share event providers must yield Event values")
            if end is not None and event.timestamp > end:
                break
            if start is None or event.timestamp >= start:
                yield event


class InputSource:
    """Validate new input independently of the trusted journal replay stream."""

    def __init__(self, source: Any, through: pd.Timestamp | None, *, market: bool = False) -> None:
        self.source_id = source.source_id
        self._source = source
        self._through = through
        self._market = market

    def events(self, *, start: Any = None, end: Any = None) -> Iterator[Event]:
        for event in self._source.events(start=start, end=end):
            if not self._market:
                validate_input(event)
            if self._through is not None and event.timestamp <= self._through:
                raise ValueError(f"Input overlaps the restored journal: {event.timestamp}")
            yield event


class TimerProvider(BaseEventSource):
    """Lazily generate deterministic timer events."""

    def __init__(
        self,
        values: Iterable[tuple[Any, Any]],
        *,
        event_type: str = "TIMER",
        sequence: int | None = None,
        source_id: str = "timer",
    ) -> None:
        super().__init__(source_id)
        self._values = values
        self._event_type = event_type
        self._sequence = sequence

    def raw_events(self) -> Iterator[Event]:
        for timestamp, payload in self._values:
            yield Event(
                self._event_type,
                pd.Timestamp(timestamp),
                payload,
                sequence=self._sequence,
                source_id=self.source_id,
            )


def cash_dividend_event(
    timestamp: Any,
    action: CashDividend,
    *,
    sequence: int | None = None,
    source_id: str = "corporate_action",
) -> Event:
    return Event(
        "CASH_DIVIDEND",
        pd.Timestamp(timestamp),
        action,
        sequence=sequence,
        source_id=source_id,
        event_id=f"dividend:{action.code}:{action.action_id or pd.Timestamp(timestamp)}",
        record=True,
    )


def stock_split_event(
    timestamp: Any,
    action: StockSplit,
    *,
    sequence: int | None = None,
    source_id: str = "corporate_action",
) -> Event:
    return Event(
        "STOCK_SPLIT",
        pd.Timestamp(timestamp),
        action,
        sequence=sequence,
        source_id=source_id,
        event_id=f"split:{action.code}:{action.action_id or pd.Timestamp(timestamp)}",
        record=True,
    )


def cash_flow_event(
    timestamp: Any,
    flow: CashFlow,
    *,
    sequence: int | None = None,
    source_id: str = "cash_flow",
) -> Event:
    return Event(
        "CASH_FLOW",
        pd.Timestamp(timestamp),
        flow,
        sequence=sequence,
        source_id=source_id,
        event_id=f"cash_flow:{flow.flow_id}",
        record=True,
    )


__all__ = [
    "IterableAshareProvider",
    "MarketBarProvider",
    "TimerProvider",
    "cash_dividend_event",
    "cash_flow_event",
    "stock_split_event",
]
