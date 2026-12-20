"""A-share order constraints and pure bar matching rules."""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any, cast

import pandas as pd
from base_strategy import Event

from .cost import NoCommission, NoSlippage
from .model import AShareExecution, AShareOrder, OrderFact, OrderIntent, OrderStatusFact
from .state import AShareState


class AShareConstraints:
    """Validate intents and calculate confirmed market facts without mutating state."""

    def __init__(self, *, state: AShareState, commission: Any | None = None, slippage: Any | None = None) -> None:
        self.state = state
        self.commission = commission or NoCommission()
        self.slippage = slippage or NoSlippage()

    def accept(self, intent: OrderIntent) -> OrderFact:
        if intent.account_id != self.state.account_id:
            return OrderFact(intent, 0, AShareOrder.REJECTED, "account_id does not match")
        requested = float(intent.quantity)
        lot = self.state.lot_size
        quantity = int(requested) // lot * lot
        if intent.side == AShareOrder.SELL:
            available = self.state.available_quantity(intent.code, intent.timestamp)
            if available <= 0:
                return OrderFact(intent, 0, AShareOrder.MARGIN, "no sellable shares")
            if requested.is_integer() and requested <= available:
                quantity = int(requested)
            elif quantity > available:
                return OrderFact(intent, 0, AShareOrder.MARGIN, "insufficient sellable shares")
        if quantity <= 0:
            return OrderFact(intent, 0, AShareOrder.REJECTED, "quantity rounds to zero")
        return OrderFact(intent, quantity, AShareOrder.ACCEPTED)

    def match(self, bar: pd.DataFrame, timestamp: Any) -> list[Event]:
        if not isinstance(bar, pd.DataFrame):
            raise TypeError("Market bar must be a pandas DataFrame")
        timestamp = pd.Timestamp(timestamp)
        if pd.isna(timestamp):
            raise ValueError("Market bar requires a valid timestamp")
        timestamp = cast(pd.Timestamp, timestamp)
        active = [
            order for order in self.state.orders.values()
            if order.status in AShareOrder.ACTIVE and order.created_at < timestamp and order.remaining > 0
        ]
        if not active:
            return []
        rows = self._rows_for_orders(bar, active)
        remaining_volume = {
            code: int(float(row["volume"])) if "volume" in row and self._positive_finite(row["volume"]) else 0
            for code, row in rows.items()
            if "volume" in row
        }
        available_cash = self.state.available_cash()
        available_quantity = {
            code: self.state.available_quantity(code, timestamp)
            for code in {order.code for order in active if order.side == AShareOrder.SELL}
        }
        events: list[Event] = []
        for order in active:
            expired = self._status_if_expired(order, timestamp)
            if expired is not None:
                events.append(expired)
                continue
            row = rows.get(order.code)
            if row is None:
                continue
            if any(pd.notna(flag) and bool(flag) for flag in (row.get("suspended"), row.get("st"))):
                if order.status != AShareOrder.UNQUALIFIED:
                    events.append(self.status_event(order, timestamp, AShareOrder.UNQUALIFIED, "security is not tradable"))
                continue
            base_price, triggered = self._match(order, row)
            if triggered and not order.triggered:
                events.append(self.status_event(order, timestamp, AShareOrder.TRIGGERED, triggered=True))
            if base_price is None:
                continue
            quantity = min(int(order.remaining), remaining_volume.get(order.code, int(order.remaining)))
            if quantity <= 0:
                continue
            if order.side == AShareOrder.SELL and available_quantity[order.code] < quantity:
                events.append(self.status_event(order, timestamp, AShareOrder.MARGIN, "insufficient sellable shares", triggered=triggered))
                continue
            fill_price = float(self.slippage(order, {**row, "base_price": base_price, "quantity": quantity}))
            if not self._positive_finite(fill_price):
                continue
            if order.execution_type in {AShareOrder.LIMIT, AShareOrder.STOPLIMIT, AShareOrder.TARGETLIMIT}:
                if order.limit_price is None:
                    continue
                bound = min if order.side == AShareOrder.BUY else max
                fill_price = bound(fill_price, order.limit_price)
            commission = float(self.commission(order, fill_price, quantity))
            if not self._positive_finite(commission) and commission != 0:
                events.append(self.status_event(order, timestamp, AShareOrder.REJECTED, "invalid commission"))
                continue
            execution = AShareExecution(
                execution_id=f"execution:{order.order_id}:{len(order.executions) + 1}",
                order_id=order.order_id,
                account_id=order.account_id,
                timestamp=timestamp,
                side=order.side,
                code=order.code,
                quantity=quantity,
                price=fill_price,
                commission=commission,
            )
            if available_cash + execution.cashflow < -1e-9:
                events.append(self.status_event(order, timestamp, AShareOrder.MARGIN, "insufficient cash", triggered=triggered))
                continue
            # Only fills consume resources. T+1 leaves the opening sell budget unchanged on buys.
            available_cash += execution.cashflow
            if order.side == AShareOrder.SELL:
                available_quantity[order.code] -= quantity
            if order.code in remaining_volume:
                remaining_volume[order.code] -= quantity
            events.append(Event("EXECUTION", timestamp, execution, source_id="matching", event_id=execution.execution_id, record=True))
            status = AShareOrder.FILLED if quantity == order.remaining else AShareOrder.PARTIAL
            events.append(self.status_event(order, timestamp, status, triggered=triggered))
        return events

    def status_event(self, order: AShareOrder, timestamp: pd.Timestamp, status: str, reason: str = "", *, triggered: bool = False) -> Event:
        return Event(
            "ORDER_STATUS", timestamp, OrderStatusFact(order.order_id, timestamp, status, reason, triggered),
            source_id="matching", event_id=f"status:{order.order_id}:{status}:{timestamp}", record=True,
        )

    @staticmethod
    def _rows_for_orders(bar: pd.DataFrame, orders: Iterable[AShareOrder]) -> dict[str, dict[str, Any]]:
        codes = list(dict.fromkeys(order.code for order in orders))
        index = bar.index.map(str)
        if not index.is_unique:
            raise ValueError("Duplicate security codes in market bar")
        positions = {code: pos for pos, code in enumerate(index)}
        columns = tuple(bar.columns)
        return {code: dict(zip(columns, bar.iloc[positions[code]].tolist())) for code in codes if code in positions}

    def _status_if_expired(self, order: AShareOrder, timestamp: pd.Timestamp) -> Event | None:
        if order.valid_until is not None and timestamp > order.valid_until:
            return self.status_event(order, timestamp, AShareOrder.EXPIRED, "validity deadline passed")
        return None

    def _match(self, order: AShareOrder, row: dict[str, Any]) -> tuple[float | None, bool]:
        try:
            opening = float(row["open"])
            high = float(row.get("high", opening))
            low = float(row.get("low", opening))
        except (KeyError, TypeError, ValueError):
            return None, order.triggered
        if not all(self._positive_finite(value) for value in (opening, high, low)):
            return None, order.triggered
        kind = order.execution_type
        if kind == AShareOrder.MARKET:
            return opening, order.triggered
        if kind == AShareOrder.LIMIT or (order.triggered and kind in {AShareOrder.STOPLIMIT, AShareOrder.TARGETLIMIT}):
            return self._limit(order, high, low), order.triggered
        trigger = order.trigger_price
        if trigger is None:
            return None, order.triggered
        buy = order.side == AShareOrder.BUY
        extreme = high if buy else low
        opened = opening >= trigger if buy else opening <= trigger
        if not opened and not (extreme >= trigger if buy else extreme <= trigger):
            return None, order.triggered
        if kind in {AShareOrder.STOP, AShareOrder.TARGET}:
            return (max(opening, trigger) if buy else min(opening, trigger)), True
        if kind == AShareOrder.TARGETLIMIT:
            return None, True
        if kind == AShareOrder.STOPLIMIT:
            limit = order.limit_price
            if limit is None:
                return None, True
            if not opened:
                close = row.get("close")
                witness = extreme
                if close is not None and self._positive_finite(close):
                    witness = min(extreme, float(close)) if buy else max(extreme, float(close))
                if (buy and witness > limit) or (not buy and witness < limit):
                    return None, True
            return self._limit(order, high, low), True
        return None, order.triggered

    @staticmethod
    def _limit(order: AShareOrder, high: float, low: float) -> float | None:
        limit = order.limit_price
        if limit is None:
            return None
        if order.side == AShareOrder.BUY and low <= limit:
            return min(high, limit)
        if order.side == AShareOrder.SELL and high >= limit:
            return max(low, limit)
        return None

    @staticmethod
    def _positive_finite(value: Any) -> bool:
        try:
            return math.isfinite(float(value)) and float(value) > 0
        except (TypeError, ValueError):
            return False


__all__ = ["AShareConstraints"]
