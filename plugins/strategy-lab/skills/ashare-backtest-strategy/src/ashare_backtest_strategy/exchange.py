"""Deterministic A-share matching and order lifecycle reducer inputs."""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Any

import pandas as pd

from base_strategy import Event

from .account import AShareAccount
from .cost import FixedRateCommission, NoSlippage, VolumeShareSlippage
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
        self._execution_number = 0

    @property
    def order_queue(self) -> list[AShareOrder]:
        return list(self.pending)

    def accept(self, intent: OrderIntent) -> tuple[OrderFact, AShareOrder | None]:
        quantity = self.account.round_lot_down(intent.quantity)
        if quantity <= 0:
            return OrderFact(intent, 0.0, AShareOrder.REJECTED, "quantity rounds to zero"), None
        position = self.account.positions.get(intent.code)
        if (
            intent.side == AShareOrder.SELL
            and (position is None or position.available_quantity(
                intent.timestamp,
                enforce_t1=self.account.enforce_t1,
            ) <= 0)
        ):
            return OrderFact(intent, quantity, AShareOrder.MARGIN, "no sellable shares"), None
        order = AShareOrder(
            order_id=intent.order_id,
            account_id=intent.account_id,
            created_at=intent.timestamp,
            side=intent.side,
            code=intent.code,
            quantity=float(quantity),
            execution_type=intent.execution_type,
            limit_price=intent.limit_price,
            trigger_price=intent.trigger_price,
            valid_until=intent.valid_until,
            client_id=intent.client_id,
            source=intent.source,
            meta=intent.metadata,
        )
        return OrderFact(intent, float(quantity), AShareOrder.ACCEPTED), order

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
        timestamp = pd.Timestamp(timestamp)
        rows = self._rows_for_orders(bar)
        remaining_volume = {
            code: float(row.get("volume"))
            for code, row in rows.items()
            if row.get("volume") is not None and self._positive_finite(row.get("volume"))
        }
        available_cash = self.account.available_cash
        available_quantity = {
            order.code: self.account.available_quantity(order.code, timestamp)
            for order in self.pending
            if order.side == AShareOrder.SELL
        }
        events: list[Event] = []
        still_pending: deque[AShareOrder] = deque()

        for order in list(self.pending):
            row = rows.get(order.code)
            status_event = self._status_if_expired(order, timestamp)
            if status_event is not None:
                events.append(status_event)
                continue
            if row is None:
                still_pending.append(order)
                continue
            matched = self._match(order, row)
            if matched is None:
                still_pending.append(order)
                continue
            base_price, quantity, triggered = matched
            if triggered and not order.triggered:
                events.append(
                    self._status(
                        order,
                        timestamp,
                        AShareOrder.TRIGGERED,
                        triggered=True,
                    )
                )
            if base_price is None:
                still_pending.append(order)
                continue
            if order.code in remaining_volume:
                quantity = min(quantity, remaining_volume[order.code])
            if quantity <= 0:
                still_pending.append(order)
                continue
            fill_price = float(self.slippage(order, {**row, "base_price": base_price}))
            if not self._positive_finite(fill_price):
                still_pending.append(order)
                continue
            commission = float(self.commission(order, fill_price, quantity))
            if not self._positive_finite(commission) and commission != 0:
                events.append(
                    self._status(
                        order,
                        timestamp,
                        AShareOrder.REJECTED,
                        "invalid commission",
                    )
                )
                continue
            if bool(row.get("suspended", False)) or bool(row.get("st", False)):
                events.append(
                    self._status(
                        order,
                        timestamp,
                        AShareOrder.UNQUALIFIED,
                        "security is not tradable",
                        triggered=triggered,
                    )
                )
                continue
            if order.side == AShareOrder.BUY and fill_price * quantity + commission > available_cash + 1e-9:
                events.append(
                    self._status(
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
                    self._status(
                        order,
                        timestamp,
                        AShareOrder.MARGIN,
                        "insufficient sellable shares",
                        triggered=triggered,
                    )
                )
                continue
            self._execution_number += 1
            execution = AShareExecution(
                execution_id=f"execution:{self._execution_number}",
                order_id=order.order_id,
                account_id=order.account_id,
                timestamp=timestamp,
                side=order.side,
                code=order.code,
                quantity=quantity,
                price=fill_price,
                commission=commission,
            )
            will_fill = quantity >= order.remaining - 1e-9
            if order.side == AShareOrder.BUY:
                available_cash -= fill_price * quantity + commission
            else:
                available_quantity[order.code] = available_quantity.get(order.code, 0.0) - quantity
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
            if will_fill:
                events.append(
                    self._status(
                        order,
                        timestamp,
                        AShareOrder.FILLED,
                        triggered=triggered,
                    )
                )
            else:
                still_pending.append(order)
                events.append(
                    self._status(
                        order,
                        timestamp,
                        AShareOrder.PARTIAL,
                        triggered=triggered,
                    )
                )
        self.pending = still_pending
        return events

    def _rows_for_orders(self, bar: pd.DataFrame) -> dict[str, dict[str, Any]]:
        if not isinstance(bar, pd.DataFrame):
            raise TypeError("Market bar must be a pandas DataFrame")
        codes = {order.code for order in self.pending}
        rows: dict[str, dict[str, Any]] = {}
        for code, row in bar.loc[[str(value) in codes for value in bar.index]].iterrows():
            rows.setdefault(str(code), row.to_dict())
        return rows

    def _status_if_expired(
        self,
        order: AShareOrder,
        timestamp: pd.Timestamp,
        *,
        sequence: int | None = None,
    ) -> Event | None:
        if order.valid_until is not None and timestamp > order.valid_until:
            return self._status(
                order,
                timestamp,
                AShareOrder.EXPIRED,
                "validity deadline passed",
                sequence=sequence,
            )
        return None

    def _status(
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

    def _match(self, order: AShareOrder, row: dict[str, Any]) -> tuple[float | None, float, bool] | None:
        try:
            opening = float(row.get("open", row.get("close")))
            high = float(row.get("high", opening))
            low = float(row.get("low", opening))
        except (TypeError, ValueError):
            return None
        if not all(self._positive_finite(value) for value in (opening, high, low)):
            return None
        triggered = order.triggered
        base: float | None = None
        if order.execution_type == AShareOrder.MARKET:
            base = opening
        elif order.execution_type == AShareOrder.LIMIT:
            base = self._limit(order, high, low)
        elif order.execution_type in {AShareOrder.STOP, AShareOrder.TARGET}:
            if order.side == AShareOrder.BUY and high >= float(order.trigger_price):
                base, triggered = max(opening, float(order.trigger_price)), True
            elif order.side == AShareOrder.SELL and low <= float(order.trigger_price):
                base, triggered = min(opening, float(order.trigger_price)), True
        if order.execution_type in {AShareOrder.STOPLIMIT, AShareOrder.TARGETLIMIT}:
            if order.trigger_price is None and not order.triggered:
                return None
            if not order.triggered:
                hit = (high >= float(order.trigger_price)) if order.side == AShareOrder.BUY else (low <= float(order.trigger_price))
                if not hit:
                    return None
                triggered = True
                if order.execution_type == AShareOrder.TARGETLIMIT:
                    return None, 0.0, True
            base = self._limit(order, high, low)
        if base is None:
            return (None, 0.0, triggered) if triggered else None
        quantity = order.remaining
        if "volume" in row:
            volume = row.get("volume")
            if volume is None or not self._positive_finite(volume):
                return None
            quantity = min(quantity, float(volume))
        if order.execution_type in {AShareOrder.LIMIT, AShareOrder.STOPLIMIT, AShareOrder.TARGETLIMIT}:
            if order.limit_price is None:
                return None
            base = min(base, float(order.limit_price)) if order.side == AShareOrder.BUY else max(base, float(order.limit_price))
        return base, quantity, triggered

    @staticmethod
    def _limit(order: AShareOrder, high: float, low: float) -> float | None:
        if order.side == AShareOrder.BUY and low <= float(order.limit_price):
            return min(high, float(order.limit_price))
        if order.side == AShareOrder.SELL and high >= float(order.limit_price):
            return max(low, float(order.limit_price))
        return None

    @staticmethod
    def _positive_finite(value: Any) -> bool:
        try:
            return math.isfinite(float(value)) and float(value) > 0
        except (TypeError, ValueError):
            return False


__all__ = ["AShareExchange"]
