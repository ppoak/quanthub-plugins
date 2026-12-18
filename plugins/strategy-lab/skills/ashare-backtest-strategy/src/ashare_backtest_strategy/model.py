"""A-share order, execution, position, and corporate-action facts."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from math import isfinite
from typing import Any

import pandas as pd


class AShareOrder:
    """Mutable order projection created from an immutable strategy intent."""

    BUY = "BUY"
    SELL = "SELL"
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    STOP = "STOP"
    STOPLIMIT = "STOPLIMIT"
    TARGET = "TARGET"
    TARGETLIMIT = "TARGETLIMIT"

    ACCEPTED = "ACCEPTED"
    TRIGGERED = "TRIGGERED"
    PARTIAL = "PARTIAL"
    FILLED = "FILLED"
    REJECTED = "REJECTED"
    MARGIN = "MARGIN"
    EXPIRED = "EXPIRED"
    CANCELED = "CANCELED"
    UNQUALIFIED = "UNQUALIFIED"

    TERMINAL = frozenset({FILLED, REJECTED, MARGIN, EXPIRED, CANCELED})

    def __init__(
        self,
        *,
        order_id: str,
        account_id: str,
        created_at: pd.Timestamp,
        side: str,
        code: str,
        quantity: float,
        execution_type: str = MARKET,
        limit_price: float | None = None,
        trigger_price: float | None = None,
        valid_until: pd.Timestamp | None = None,
        status: str = ACCEPTED,
        client_id: str = "",
        source: str = "",
        meta: dict[str, Any] | None = None,
        reason: str = "",
    ) -> None:
        self.order_id = str(order_id)
        self.account_id = str(account_id)
        self.created_at = pd.Timestamp(created_at)
        self.side = str(side)
        self.code = str(code)
        self.quantity = float(quantity)
        self.execution_type = str(execution_type)
        self.limit_price = limit_price
        self.trigger_price = trigger_price
        self.valid_until = None if valid_until is None else pd.Timestamp(valid_until)
        self.status = str(status)
        self.client_id = str(client_id)
        self.source = str(source)
        self.meta = dict(meta or {})
        self.reason = str(reason)
        self.triggered = False
        self.filled = 0.0
        self.amount = 0.0
        self.commission = 0.0
        self.executions: list[str] = []

    @property
    def remaining(self) -> float:
        return max(self.quantity - self.filled, 0.0)

    @property
    def executed_price(self) -> float:
        return self.amount / self.filled if self.filled else 0.0

    @property
    def comm(self) -> float:
        return self.commission

    def validate_execution(self, execution: AShareExecution) -> None:
        if (execution.order_id, execution.account_id, execution.code, execution.side) != (
            self.order_id, self.account_id, self.code, self.side
        ):
            raise ValueError(f"Execution does not match order: {self.order_id}")
        if self.status in self.TERMINAL or execution.timestamp <= self.created_at:
            raise ValueError(f"Order is not eligible for execution: {self.order_id}")
        if self.valid_until is not None and execution.timestamp > self.valid_until:
            raise ValueError(f"Execution after order deadline: {self.order_id}")
        if self.execution_type in {self.LIMIT, self.STOPLIMIT, self.TARGETLIMIT} and self.limit_price is not None and (
            (self.side == self.BUY and execution.price > self.limit_price)
            or (self.side == self.SELL and execution.price < self.limit_price)
        ):
            raise ValueError(f"Execution violates limit price: {self.order_id}")
        if execution.quantity > self.remaining:
            raise ValueError(f"Execution quantity exceeds order remaining: {self.order_id}")

    def attach(self, execution: AShareExecution) -> None:
        self.executions.append(execution.execution_id)
        self.filled += execution.quantity
        self.amount += execution.price * execution.quantity
        self.commission += execution.commission
        self.status = self.FILLED if self.remaining <= 1e-9 else self.PARTIAL

    def apply_status(self, status: str, *, reason: str = "", triggered: bool = False) -> None:
        self.status = str(status)
        self.reason = str(reason)
        self.triggered = self.triggered or bool(triggered)

    def __repr__(self) -> str:
        return (
            f"AShareOrder({self.order_id}, {self.side} {self.code} "
            f"{self.filled:g}/{self.quantity:g}, {self.status})"
        )


@dataclass(frozen=True, slots=True)
class OrderIntent:
    """Strategy intent; it is not a transaction or a fill."""

    order_id: str
    account_id: str
    timestamp: pd.Timestamp
    side: str
    code: str
    quantity: float
    execution_type: str = AShareOrder.MARKET
    limit_price: float | None = None
    trigger_price: float | None = None
    valid_until: pd.Timestamp | None = None
    client_id: str = ""
    source: str = "strategy"
    meta: tuple[tuple[str, Any], ...] = ()

    def __post_init__(self) -> None:
        if self.side not in {AShareOrder.BUY, AShareOrder.SELL}:
            raise ValueError(f"Unsupported order side: {self.side}")
        if not self.code or not self.account_id or not self.order_id:
            raise ValueError("Order code, account_id and order_id are required")
        if not isfinite(float(self.quantity)) or float(self.quantity) <= 0:
            raise ValueError("Order quantity must be positive and finite")
        if self.execution_type not in {
            AShareOrder.MARKET,
            AShareOrder.LIMIT,
            AShareOrder.STOP,
            AShareOrder.STOPLIMIT,
            AShareOrder.TARGET,
            AShareOrder.TARGETLIMIT,
        }:
            raise ValueError(f"Unsupported order type: {self.execution_type}")
        object.__setattr__(self, "timestamp", pd.Timestamp(self.timestamp))
        if self.valid_until is not None:
            object.__setattr__(self, "valid_until", pd.Timestamp(self.valid_until))
        if pd.isna(self.timestamp) or (self.valid_until is not None and pd.isna(self.valid_until)):
            raise ValueError("Order times must not be NaT")
        for price in (self.limit_price, self.trigger_price):
            if price is not None and (not isfinite(price) or price <= 0):
                raise ValueError("Order prices must be positive and finite")
        if self.execution_type in {
            AShareOrder.LIMIT,
            AShareOrder.STOPLIMIT,
            AShareOrder.TARGETLIMIT,
        } and self.limit_price is None:
            raise ValueError("Limit orders require limit_price")
        if self.execution_type in {
            AShareOrder.STOP,
            AShareOrder.STOPLIMIT,
            AShareOrder.TARGET,
            AShareOrder.TARGETLIMIT,
        } and self.trigger_price is None:
            raise ValueError("Conditional orders require trigger_price")

    @property
    def metadata(self) -> dict[str, Any]:
        return dict(self.meta)


@dataclass(frozen=True, slots=True)
class OrderFact:
    """Confirmed acceptance or rejection of one order intent."""

    intent: OrderIntent
    quantity: float
    status: str
    reason: str = ""


@dataclass(frozen=True, slots=True)
class OrderStatusFact:
    """Confirmed status change for an accepted order."""

    order_id: str
    timestamp: pd.Timestamp
    status: str
    reason: str = ""
    triggered: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", pd.Timestamp(self.timestamp))


@dataclass(frozen=True, slots=True)
class AShareExecution:
    """Confirmed trade execution fact."""

    execution_id: str
    order_id: str
    account_id: str
    timestamp: pd.Timestamp
    side: str
    code: str
    quantity: float
    price: float
    commission: float
    source: str = "exchange"

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", pd.Timestamp(self.timestamp))
        if self.side not in {AShareOrder.BUY, AShareOrder.SELL}:
            raise ValueError(f"Execution side must be BUY or SELL: {self.side}")
        if not all((self.execution_id, self.order_id, self.account_id, self.code)) or pd.isna(self.timestamp):
            raise ValueError("Execution identity and timestamp are required")
        if self.quantity <= 0 or not float(self.quantity).is_integer():
            raise ValueError("Execution quantity must be a positive whole number of shares")
        if not isfinite(self.price) or self.price <= 0 or not isfinite(self.commission) or self.commission < 0:
            raise ValueError("Invalid execution price or commission")
        if not isfinite(self.cashflow):
            raise ValueError("Non-finite execution cash flow")

    @property
    def datetime(self) -> pd.Timestamp:
        return self.timestamp

    @property
    def comm(self) -> float:
        return self.commission

    @property
    def cashflow(self) -> float:
        gross = self.quantity * self.price
        return -gross - self.commission if self.side == AShareOrder.BUY else gross - self.commission


@dataclass(frozen=True, slots=True)
class CashDividend:
    """Cash dividend policy; tax must be stated explicitly."""

    code: str
    cash_per_share: float
    tax_rate: float | None
    action_id: str = ""

    def __post_init__(self) -> None:
        if not self.code:
            raise ValueError("Dividend code must not be empty")
        if self.tax_rate is None or not 0 <= float(self.tax_rate) <= 1:
            raise ValueError("Cash dividend tax_rate must be explicitly set in [0, 1]")
        if not isfinite(float(self.cash_per_share)) or float(self.cash_per_share) < 0:
            raise ValueError("Cash dividend amount must be finite and non-negative")

    @property
    def net_per_share(self) -> float:
        assert self.tax_rate is not None
        return float(self.cash_per_share) * (1.0 - self.tax_rate)


@dataclass(frozen=True, slots=True)
class StockSplit:
    """Stock split, bonus, or transfer ratio applied without trade turnover."""

    code: str
    ratio: float
    action_id: str = ""

    def __post_init__(self) -> None:
        if not self.code:
            raise ValueError("Split code must not be empty")
        if not isfinite(float(self.ratio)) or float(self.ratio) <= 1:
            raise ValueError("Forward stock split ratio must be finite and greater than one")


@dataclass(frozen=True, slots=True)
class CashFlow:
    """Confirmed external cash movement; it is not a trade."""

    account_id: str
    amount: float
    flow_id: str

    def __post_init__(self) -> None:
        if not self.account_id or not self.flow_id:
            raise ValueError("Cash flow account_id and flow_id are required")
        if not isfinite(float(self.amount)):
            raise ValueError("Cash flow amount must be finite")


@dataclass(frozen=True, slots=True)
class MarketBar:
    timestamp: pd.Timestamp
    bar: Any

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", pd.Timestamp(self.timestamp))


@dataclass(frozen=True, slots=True)
class Valuation:
    timestamp: pd.Timestamp
    prices: tuple[tuple[str, float], ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", pd.Timestamp(self.timestamp))

    @classmethod
    def from_frame(
        cls,
        timestamp: pd.Timestamp,
        bar: Any,
        *,
        codes: Iterable[str] | None = None,
    ) -> Valuation:
        values: list[tuple[str, float]] = []
        close = bar["close"]
        selected = close.index if codes is None else sorted(codes)
        for code in selected:
            value = close.get(code)
            if value is None or pd.isna(value):
                continue
            price = float(value)
            if isfinite(price) and price > 0:
                values.append((str(code), price))
        return cls(timestamp, tuple(values))

    def as_mapping(self) -> dict[str, float]:
        return dict(self.prices)


@dataclass(frozen=True, slots=True)
class Snapshot:
    timestamp: pd.Timestamp
    cash: float
    market_value: float
    net_asset_value: float
    positions: int
    receivable: float = 0.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", pd.Timestamp(self.timestamp))


@dataclass(slots=True)
class ASharePosition:
    """FIFO position state with materialized T+1 availability."""

    code: str
    quantity: float = 0.0
    book_value: float = 0.0
    price: float = 0.0
    realized_pnl: float = 0.0
    locked: int = 0
    _lots: deque[tuple[float, float]] = field(default_factory=deque, repr=False)
    _buy_quantity_by_date: dict[Any, float] = field(default_factory=dict, repr=False)

    @property
    def shares_held(self) -> float:
        return self.quantity

    @property
    def market_value(self) -> float:
        return self.quantity * self.price

    @property
    def unrealized_pnl(self) -> float:
        return self.market_value - self.book_value

    def available_quantity(self, timestamp: Any, *, enforce_t1: bool = True) -> float:
        today = self._buy_quantity_by_date.get(pd.Timestamp(timestamp).date(), 0.0) if enforce_t1 else 0.0
        return max(self.quantity - self.locked - today, 0.0)

    def update_price(self, price: float) -> None:
        if isfinite(float(price)) and float(price) > 0:
            self.price = float(price)

    def apply_execution(self, execution: AShareExecution) -> None:
        quantity = float(execution.quantity)
        price = float(execution.price)
        if execution.side == AShareOrder.BUY:
            self.quantity += quantity
            self.book_value += quantity * price
            self._lots.append((quantity, price))
            date = execution.timestamp.date()
            self._buy_quantity_by_date[date] = self._buy_quantity_by_date.get(date, 0.0) + quantity
            self.price = price
            return
        if execution.side != AShareOrder.SELL:
            raise ValueError(f"Unsupported position execution side: {execution.side}")
        if quantity > self.quantity + 1e-9:
            raise ValueError(f"Cannot sell more than held for {self.code}")
        remaining = quantity
        while remaining > 1e-9:
            lot_quantity, lot_price = self._lots[0]
            consumed = min(lot_quantity, remaining)
            self.book_value -= consumed * lot_price
            self.realized_pnl += consumed * (price - lot_price)
            lot_quantity -= consumed
            remaining -= consumed
            if lot_quantity <= 1e-9:
                self._lots.popleft()
            else:
                self._lots[0] = (lot_quantity, lot_price)
        self.quantity -= quantity
        if abs(self.quantity) <= 1e-9:
            self.quantity = 0.0
        if abs(self.book_value) <= 1e-9:
            self.book_value = 0.0
        self.price = price

    def apply_split(self, ratio: float, shares: int) -> None:
        ratio = float(ratio)
        self.quantity += shares
        self.locked += shares
        self.price = self.price / ratio if self.price else 0.0
        self._lots = deque((quantity * ratio, price / ratio) for quantity, price in self._lots)
        self._buy_quantity_by_date = {
            date: quantity * ratio for date, quantity in self._buy_quantity_by_date.items()
        }


__all__ = [
    "AShareExecution",
    "AShareOrder",
    "ASharePosition",
    "CashDividend",
    "CashFlow",
    "MarketBar",
    "OrderFact",
    "OrderIntent",
    "OrderStatusFact",
    "Snapshot",
    "StockSplit",
    "Valuation",
]
