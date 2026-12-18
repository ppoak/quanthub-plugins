"""A-share event providers and event constructors."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import replace
from typing import Any

import pandas as pd

from base_strategy import BaseEventSource, Event

from .model import CashDividend, CashFlow, MarketBar, StockSplit


class MarketBarProvider(BaseEventSource):
    """Lazily convert ordered date/bar pairs into one shared engine stream."""

    def __init__(self, bars: Iterable[tuple[Any, Any]], *, source_id: str = "market") -> None:
        super().__init__(source_id)
        self._bars = bars

    def raw_events(self) -> Iterator[Event]:
        for timestamp, bar in self._bars:
            yield Event(
                "MARKET_BAR",
                pd.Timestamp(timestamp),
                MarketBar(pd.Timestamp(timestamp), bar),
                sequence=0,
                source_id=self.source_id,
            )


class IterableAshareProvider(BaseEventSource):
    """Wrap external A-share events without materializing them."""

    def __init__(self, values: Iterable[Event], *, source_id: str = "external") -> None:
        super().__init__(source_id)
        self._values = values

    def raw_events(self) -> Iterable[Event]:
        for event in self._values:
            if not isinstance(event, Event):
                raise TypeError("A-share event providers must yield Event values")
            if event.source_id != self.source_id:
                yield replace(event, source_id=self.source_id)
            else:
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
        event_id=action.action_id or f"dividend:{action.code}:{pd.Timestamp(timestamp)}",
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
        event_id=action.action_id or f"split:{action.code}:{pd.Timestamp(timestamp)}",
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
