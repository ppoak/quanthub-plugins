"""Deterministic A-share matching and order lifecycle reducer inputs."""

from __future__ import annotations

import math
from collections import deque
from typing import Any

import pandas as pd
from base_strategy import Event

from .account import AShareAccount
from .cost import NoSlippage
from .model import (
    AShareExecution,
    AShareOrder,
    OrderFact,
    OrderIntent,
    OrderStatusFact,
)


class AShareExchange:
    """Pure matching service; confirmed events, not direct state mutation, settle the account."""

    def __init__(
        self,
        account: AShareAccount,
        *,
        commission: Any,
        slippage: Any | None = None,
    ) -> None:
        self.account = account
        self.commission = commission
        self.slippage = slippage or NoSlippage()
        self.pending: deque[AShareOrder] = deque()
        self.orders: dict[str, AShareOrder] = {}

    @property
    def order_queue(self) -> list[AShareOrder]:
        return list(self.pending)

    def accept(self, intent: OrderIntent) -> tuple[OrderFact, AShareOrder | None]:
        """Validate the intent; the reducer materializes the resulting order fact."""
        if intent.account_id != self.account.account_id:
            return OrderFact(intent, 0, AShareOrder.REJECTED, "account_id does not match"), None
        requested = float(intent.quantity)
        quantity = self.account.round_lot_down(requested)
        selling = intent.side == AShareOrder.SELL
        position = self.account.positions.get(intent.code) if selling else None
        if (
            position is not None
            and requested.is_integer()
            and requested <= position.quantity - position.locked
            and requested - quantity == (position.quantity - position.locked) % self.account.lot_size
        ):
            quantity = int(requested)
        if quantity <= 0:
            return OrderFact(intent, 0, AShareOrder.REJECTED, "quantity rounds to zero"), None
        if selling and self.account.available_quantity(intent.code, intent.timestamp) <= 0:
            return OrderFact(intent, quantity, AShareOrder.MARGIN, "no sellable shares"), None
        return OrderFact(intent, quantity, AShareOrder.ACCEPTED), None

    def apply_order_fact(self, fact: OrderFact) -> AShareOrder:
        """Apply a confirmed order fact to the matching service projection."""
        order = self.order_from_fact(fact)
        if fact.status == AShareOrder.ACCEPTED and order not in self.pending:
            self.pending.append(order)
        return order

    def order_from_fact(self, fact: OrderFact) -> AShareOrder:
        order = self.orders.get(fact.intent.order_id)
        if order is not None:
            return order
        order = AShareOrder(
            order_id=fact.intent.order_id,
            account_id=fact.intent.account_id,
            created_at=fact.intent.timestamp,
            side=fact.intent.side,
            code=fact.intent.code,
            quantity=fact.quantity,
            execution_type=fact.intent.execution_type,
            limit_price=fact.intent.limit_price,
            trigger_price=fact.intent.trigger_price,
            valid_until=fact.intent.valid_until,
            status=fact.status,
            client_id=fact.intent.client_id,
            source=fact.intent.source,
            meta=fact.intent.metadata,
            reason=fact.reason,
        )
        self.orders[order.order_id] = order
        return order

    def apply_order_status(self, order: AShareOrder, fact: OrderStatusFact) -> None:
        order.apply_status(fact.status, reason=fact.reason, triggered=fact.triggered)
        if fact.status in AShareOrder.TERMINAL:
            self.pending = deque(item for item in self.pending if item.order_id != order.order_id)

    def match_bar(
        self,
        bar: pd.DataFrame,
        timestamp: Any,
    ) -> list[Event]:
        if not isinstance(bar, pd.DataFrame):
            raise TypeError("Market bar must be a pandas DataFrame")
        if not self.pending:
            return []
        timestamp = pd.Timestamp(timestamp)
        if timestamp is pd.NaT:
            raise ValueError("Market bar requires a valid timestamp")
        assert isinstance(timestamp, pd.Timestamp)
        rows = self._rows_for_orders(bar)
        remaining_volume: dict[str, int] = {}
        if "volume" in bar.columns:
            for code, row in rows.items():
                volume = row["volume"]
                remaining_volume[code] = (
                    int(float(volume)) if volume is not None and self._positive_finite(volume) else 0
                )
        available_cash = self.account.available_cash
        available_quantity = {
            code: self.account.available_quantity(code, timestamp)
            for code in {order.code for order in self.pending if order.side == AShareOrder.SELL}
        }
        events: list[Event] = []

        for order in self.pending:
            status_event = self._status_if_expired(order, timestamp)
            if status_event is not None:
                events.append(status_event)
                continue
            row = rows.get(order.code)
            if row is None:
                continue
            if any(pd.notna(flag) and bool(flag) for flag in (row.get("suspended"), row.get("st"))):
                if order.status != AShareOrder.UNQUALIFIED:
                    events.append(self.status_event(
                        order, timestamp, AShareOrder.UNQUALIFIED, "security is not tradable",
                    ))
                continue
            base_price, triggered = self._match(order, row)
            if triggered and not order.triggered:
                events.append(
                    self.status_event(
                        order,
                        timestamp,
                        AShareOrder.TRIGGERED,
                        triggered=True,
                    )
                )
            if base_price is None:
                continue
            remaining = int(order.remaining)
            quantity = min(remaining, remaining_volume.get(order.code, remaining))
            if quantity <= 0:
                continue
            fill_price = float(self.slippage(order, {**row, "base_price": base_price}))
            if not self._positive_finite(fill_price):
                continue
            if order.execution_type in {AShareOrder.LIMIT, AShareOrder.STOPLIMIT, AShareOrder.TARGETLIMIT}:
                limit = order.limit_price
                if limit is None:
                    continue
                fill_price = min(fill_price, limit) if order.side == AShareOrder.BUY else max(fill_price, limit)
            commission = float(self.commission(order, fill_price, quantity))
            if not self._positive_finite(commission) and commission != 0:
                events.append(
                    self.status_event(
                        order,
                        timestamp,
                        AShareOrder.REJECTED,
                        "invalid commission",
                    )
                )
                continue
            if order.side == AShareOrder.BUY and fill_price * quantity + commission > available_cash + 1e-9:
                events.append(
                    self.status_event(
                        order,
                        timestamp,
                        AShareOrder.MARGIN,
                        "insufficient cash",
                        triggered=triggered,
                    )
                )
                continue
            if order.side == AShareOrder.SELL and available_quantity.get(order.code, 0.0) < quantity:
                events.append(
                    self.status_event(
                        order,
                        timestamp,
                        AShareOrder.MARGIN,
                        "insufficient sellable shares",
                        triggered=triggered,
                    )
                )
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
            # Reserve resources in queue order without changing the confirmed state.
            available_cash += execution.cashflow
            if order.side == AShareOrder.SELL:
                available_quantity[order.code] -= quantity
            elif not self.account.enforce_t1 and order.code in available_quantity:
                available_quantity[order.code] += quantity
            if order.code in remaining_volume:
                remaining_volume[order.code] -= quantity
            events.append(Event(
                "EXECUTION",
                timestamp,
                execution,
                source_id="exchange",
                event_id=execution.execution_id,
                record=True,
            ))
            status = AShareOrder.FILLED if quantity == order.remaining else AShareOrder.PARTIAL
            events.append(self.status_event(order, timestamp, status, triggered=triggered))
        return events

    def _rows_for_orders(self, bar: pd.DataFrame) -> dict[str, dict[str, Any]]:
        index = bar.index.map(str)
        if not index.is_unique:
            raise ValueError("Duplicate security codes in market bar")
        codes = list(dict.fromkeys(order.code for order in self.pending))
        found = [(code, pos) for code, pos in zip(codes, index.get_indexer(codes)) if pos >= 0]
        selected = bar.iloc[[pos for _, pos in found]]
        columns = tuple(selected.columns)
        return {
            code: dict(zip(columns, values))
            for (code, _), values in zip(found, selected.itertuples(index=False, name=None))
        }

    def _status_if_expired(
        self,
        order: AShareOrder,
        timestamp: pd.Timestamp,
        *,
        sequence: int | None = None,
    ) -> Event | None:
        if order.valid_until is not None and timestamp > order.valid_until:
            return self.status_event(
                order,
                timestamp,
                AShareOrder.EXPIRED,
                "validity deadline passed",
                sequence=sequence,
            )
        return None

    def status_event(
        self,
        order: AShareOrder,
        timestamp: pd.Timestamp,
        status: str,
        reason: str = "",
        *,
        triggered: bool = False,
        sequence: int | None = None,
    ) -> Event:
        return Event(
            "ORDER_STATUS",
            timestamp,
            OrderStatusFact(order.order_id, timestamp, status, reason, triggered),
            source_id="exchange",
            event_id=f"status:{order.order_id}:{status}:{timestamp}",
            record=True,
            sequence=sequence,
        )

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
        if kind == AShareOrder.LIMIT or (
            order.triggered and kind in {AShareOrder.STOPLIMIT, AShareOrder.TARGETLIMIT}
        ):
            return self._limit(order, high, low), order.triggered

        trigger = order.trigger_price
        if trigger is None:
            return None, order.triggered
        buy = order.side == AShareOrder.BUY
        extreme = high if buy else low
        opened_triggered = opening >= trigger if buy else opening <= trigger
        if not opened_triggered and not (extreme >= trigger if buy else extreme <= trigger):
            return None, order.triggered
        if kind in {AShareOrder.STOP, AShareOrder.TARGET}:
            return (max(opening, trigger) if buy else min(opening, trigger)), True
        if kind == AShareOrder.TARGETLIMIT:
            return None, True
        if kind == AShareOrder.STOPLIMIT:
            limit = order.limit_price
            if limit is None:
                return None, True
            if not opened_triggered:
                # The opposing extreme may have occurred before the trigger.
                # Only a qualifying triggering extreme or close proves eligibility.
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


__all__ = ["AShareExchange"]
