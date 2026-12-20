"""A-share domain facts and mutable projections."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from math import isfinite
from typing import Any, cast

import pandas as pd


@dataclass(kw_only=True)
class AShareOrder:
    """Mutable order projection created from a confirmed A-share intent."""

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
    ACTIVE = frozenset({ACCEPTED, TRIGGERED, PARTIAL, UNQUALIFIED})

    order_id: str
    account_id: str
    created_at: pd.Timestamp
    side: str
    code: str
    quantity: float
    execution_type: str = MARKET
    limit_price: float | None = None
    trigger_price: float | None = None
    valid_until: pd.Timestamp | None = None
    status: str = ACCEPTED
    reason: str = ""
    triggered: bool = False
    filled: float = 0.0
    amount: float = 0.0
    commission: float = 0.0
    executions: list[str] = field(default_factory=list)

    @property
    def remaining(self) -> float:
        return max(self.quantity - self.filled, 0.0)

    @property
    def executed_price(self) -> float:
        return self.amount / self.filled if self.filled else 0.0

    def validate_execution(self, execution: AShareExecution) -> None:
        if (execution.order_id, execution.account_id, execution.code, execution.side) != (
            self.order_id, self.account_id, self.code, self.side
        ):
            raise ValueError(f"Execution does not match order: {self.order_id}")
        if self.status in self.TERMINAL or execution.timestamp <= self.created_at:
            raise ValueError(f"Order is not eligible for execution: {self.order_id}")
        if self.valid_until is not None and execution.timestamp > self.valid_until:
            raise ValueError(f"Execution after order deadline: {self.order_id}")
        if self.execution_type in {self.LIMIT, self.STOPLIMIT, self.TARGETLIMIT} and self.limit_price is not None:
            violates = execution.price > self.limit_price if self.side == self.BUY else execution.price < self.limit_price
            if violates:
                raise ValueError(f"Execution violates limit price: {self.order_id}")
        if execution.quantity > self.remaining:
            raise ValueError(f"Execution quantity exceeds order remaining: {self.order_id}")

    def attach(self, execution: AShareExecution) -> None:
        self.executions.append(execution.execution_id)
        self.filled += execution.quantity
        self.amount += execution.price * execution.quantity
        self.commission += execution.commission

    def apply_status(self, status: str, *, reason: str = "", triggered: bool = False) -> None:
        self.status = str(status)
        self.reason = str(reason)
        self.triggered = self.triggered or bool(triggered)


@dataclass(frozen=True, slots=True)
class OrderIntent:
    """A strategy order request, never a fill."""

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

    def __post_init__(self) -> None:
        if self.side not in {AShareOrder.BUY, AShareOrder.SELL}:
            raise ValueError(f"Unsupported order side: {self.side}")
        if not self.order_id or not self.account_id or not self.code:
            raise ValueError("Order identity and code are required")
        if not isfinite(float(self.quantity)) or float(self.quantity) <= 0:
            raise ValueError("Order quantity must be positive and finite")
        if self.execution_type not in {
            AShareOrder.MARKET, AShareOrder.LIMIT, AShareOrder.STOP,
            AShareOrder.STOPLIMIT, AShareOrder.TARGET, AShareOrder.TARGETLIMIT,
        }:
            raise ValueError(f"Unsupported order type: {self.execution_type}")
        timestamp = pd.Timestamp(self.timestamp)
        valid_until = None if self.valid_until is None else pd.Timestamp(self.valid_until)
        if pd.isna(timestamp) or (valid_until is not None and pd.isna(valid_until)):
            raise ValueError("Order times must not be NaT")
        object.__setattr__(self, "timestamp", timestamp)
        object.__setattr__(self, "valid_until", valid_until)
        for price in (self.limit_price, self.trigger_price):
            if price is not None and (not isfinite(float(price)) or float(price) <= 0):
                raise ValueError("Order prices must be positive and finite")
        if self.execution_type in {AShareOrder.LIMIT, AShareOrder.STOPLIMIT, AShareOrder.TARGETLIMIT} and self.limit_price is None:
            raise ValueError("Limit orders require limit_price")
        if self.execution_type in {AShareOrder.STOP, AShareOrder.STOPLIMIT, AShareOrder.TARGET, AShareOrder.TARGETLIMIT} and self.trigger_price is None:
            raise ValueError("Conditional orders require trigger_price")


@dataclass(frozen=True, slots=True)
class OrderFact:
    intent: OrderIntent
    quantity: float
    status: str
    reason: str = ""


@dataclass(frozen=True, slots=True)
class OrderStatusFact:
    order_id: str
    timestamp: pd.Timestamp
    status: str
    reason: str = ""
    triggered: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", pd.Timestamp(self.timestamp))


@dataclass(frozen=True, slots=True)
class AShareExecution:
    execution_id: str
    order_id: str
    account_id: str
    timestamp: pd.Timestamp
    side: str
    code: str
    quantity: float
    price: float
    commission: float

    def __post_init__(self) -> None:
        timestamp = pd.Timestamp(self.timestamp)
        object.__setattr__(self, "timestamp", timestamp)
        if self.side not in {AShareOrder.BUY, AShareOrder.SELL}:
            raise ValueError(f"Execution side must be BUY or SELL: {self.side}")
        if not all((self.execution_id, self.order_id, self.account_id, self.code)) or pd.isna(timestamp):
            raise ValueError("Execution identity and timestamp are required")
        if self.quantity <= 0 or not float(self.quantity).is_integer():
            raise ValueError("Execution quantity must be a positive whole number of shares")
        if not isfinite(float(self.price)) or self.price <= 0 or not isfinite(float(self.commission)) or self.commission < 0:
            raise ValueError("Invalid execution price or commission")

    @property
    def cashflow(self) -> float:
        gross = float(self.quantity) * float(self.price)
        return -gross - float(self.commission) if self.side == AShareOrder.BUY else gross - float(self.commission)


@dataclass(frozen=True, slots=True)
class CashDividend:
    code: str
    cash_per_share: float
    tax_rate: float | None
    action_id: str = ""

    def __post_init__(self) -> None:
        if not self.code or self.tax_rate is None or not 0 <= float(self.tax_rate) <= 1:
            raise ValueError("Dividend code and explicit tax_rate in [0, 1] are required")
        if not isfinite(float(self.cash_per_share)) or self.cash_per_share < 0:
            raise ValueError("Cash dividend amount must be finite and non-negative")

    @property
    def net_per_share(self) -> float:
        if self.tax_rate is None:
            raise ValueError("Dividend tax_rate is required")
        return float(self.cash_per_share) * (1.0 - float(self.tax_rate))


@dataclass(frozen=True, slots=True)
class StockSplit:
    code: str
    ratio: float
    action_id: str = ""

    def __post_init__(self) -> None:
        if not self.code or not isfinite(float(self.ratio)) or float(self.ratio) <= 1:
            raise ValueError("Forward stock split ratio must be finite and greater than one")


@dataclass(frozen=True, slots=True)
class CashFlow:
    account_id: str
    amount: float
    flow_id: str

    def __post_init__(self) -> None:
        if not self.account_id or not self.flow_id or not isfinite(float(self.amount)):
            raise ValueError("Cash flow identity and finite amount are required")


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
    def from_frame(cls, timestamp: pd.Timestamp, bar: Any, codes: Iterable[str]) -> Valuation:
        values: list[tuple[str, float]] = []
        close = bar["close"] if "close" in bar.columns else pd.Series(dtype=float)
        for code in sorted(set(codes)):
            value = close.get(code)
            if value is not None and not pd.isna(value) and isfinite(float(value)) and float(value) > 0:
                values.append((str(code), float(value)))
        return cls(cast(pd.Timestamp, pd.Timestamp(timestamp)), tuple(values))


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
    code: str
    quantity: float = 0.0
    book_value: float = 0.0
    price: float = 0.0
    realized_pnl: float = 0.0
    locked: int = 0
    _lots: deque[tuple[float, float]] = field(default_factory=deque, repr=False)
    _buy_date: Any = field(default=None, repr=False)
    _bought_today: float = field(default=0.0, repr=False)

    @property
    def market_value(self) -> float:
        return self.quantity * self.price

    def available_quantity(self, timestamp: Any, *, enforce_t1: bool = True) -> float:
        today = self._bought_today if enforce_t1 and self._buy_date == pd.Timestamp(timestamp).date() else 0.0
        return max(self.quantity - self.locked - today, 0.0)

    def update_price(self, price: float) -> None:
        if isfinite(float(price)) and float(price) > 0:
            self.price = float(price)

    def apply_execution(self, execution: AShareExecution) -> None:
        quantity, price = float(execution.quantity), float(execution.price)
        if execution.side == AShareOrder.BUY:
            self.quantity += quantity
            self.book_value += quantity * price
            self._lots.append((quantity, price))
            if self._buy_date != execution.timestamp.date():
                self._buy_date = execution.timestamp.date()
                self._bought_today = 0.0
            self._bought_today += quantity
            self.price = price
            return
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
        self.quantity += shares
        self.locked += shares
        self.price = self.price / ratio if self.price else 0.0
        self._lots = deque((quantity * ratio, price / ratio) for quantity, price in self._lots)
        self._bought_today *= ratio


@dataclass(frozen=True, slots=True)
class AShareStateSnapshot:
    """Serializable state checkpoint for deterministic continuation."""

    timestamp: pd.Timestamp
    cash: float
    receivable: float
    positions: tuple[tuple[str, float, float, float, float, int], ...]


__all__ = [
    "AShareExecution", "AShareOrder", "ASharePosition", "CashDividend", "CashFlow",
    "MarketBar", "OrderFact", "OrderIntent", "OrderStatusFact", "Snapshot",
    "StockSplit", "Valuation", "AShareStateSnapshot",
]
