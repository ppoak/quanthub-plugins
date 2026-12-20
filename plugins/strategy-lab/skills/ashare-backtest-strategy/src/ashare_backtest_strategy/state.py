"""A-share domain state written only by registered reducers."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, cast

import pandas as pd

from .action import ActionPlan, Entitlement
from .model import (
    AShareExecution,
    AShareOrder,
    ASharePosition,
    CashDividend,
    CashFlow,
    Snapshot,
    AShareStateSnapshot,
)


@dataclass(slots=True)
class AShareState:
    """Cash, positions, orders and A-share projections owned by the engine."""

    account_id: str = "backtest"
    initial_cash: float = 0.0
    lot_size: int = 100
    enforce_t1: bool = True
    corporate_actions_enabled: bool = False
    cash: float = field(init=False)
    receivable: float = field(init=False, default=0.0)
    positions: dict[str, ASharePosition] = field(init=False, default_factory=dict)
    orders: dict[str, AShareOrder] = field(init=False, default_factory=dict)
    entitlements: dict[str, Entitlement] = field(init=False, default_factory=dict)
    registered_actions: dict[str, ActionPlan] = field(init=False, default_factory=dict)
    corporate_actions: dict[str, Entitlement] = field(init=False, default_factory=dict)
    cash_flows: dict[str, tuple[pd.Timestamp, CashFlow]] = field(init=False, default_factory=dict)
    valued_at: pd.Timestamp | None = field(init=False, default=None)
    _period_start: float = field(init=False)
    _growth: float = field(init=False, default=1.0)
    _funded: bool = field(init=False)

    def __post_init__(self) -> None:
        if not self.account_id:
            raise ValueError("account_id is required")
        if not math.isfinite(float(self.initial_cash)) or self.initial_cash < 0:
            raise ValueError("initial_cash must be finite and non-negative")
        if type(self.lot_size) is not int or self.lot_size <= 0:
            raise ValueError("lot_size must be a positive integer")
        self.account_id = str(self.account_id)
        self.initial_cash = float(self.initial_cash)
        self.cash = self.initial_cash
        self._period_start = self.cash
        self._funded = self.cash > 0

    @property
    def market_value(self) -> float:
        return sum(position.market_value for position in self.positions.values())

    @property
    def book_value(self) -> float:
        return sum(position.book_value for position in self.positions.values())

    @property
    def net_asset_value(self) -> float:
        return self.cash + self.market_value + self.receivable

    @property
    def realized_pnl(self) -> float:
        return sum(position.realized_pnl for position in self.positions.values())

    @property
    def unrealized_pnl(self) -> float:
        return sum(position.market_value - position.book_value for position in self.positions.values())

    @property
    def time_weighted_return(self) -> float | None:
        if not self._funded:
            return None
        period = self.net_asset_value / self._period_start if self._period_start else 1.0
        return self._growth * period - 1.0

    def position(self, code: str) -> ASharePosition:
        if not code:
            raise ValueError("code must not be empty")
        return self.positions.get(str(code), ASharePosition(code=str(code)))

    def available_quantity(self, code: str, timestamp: Any | None = None) -> float:
        position = self.positions.get(str(code))
        if position is None:
            return 0.0
        if timestamp is None:
            timestamp = self.valued_at if self.valued_at is not None else pd.Timestamp.min
        return position.available_quantity(timestamp, enforce_t1=self.enforce_t1)

    def available_cash(self) -> float:
        return self.cash

    def apply_execution(self, execution: AShareExecution) -> None:
        if execution.account_id != self.account_id:
            raise ValueError(f"Execution account does not match: {execution.account_id}")
        if self.cash + execution.cashflow < -1e-9 or not math.isfinite(self.cash + execution.cashflow):
            raise ValueError("Execution exceeds available cash")
        if execution.side == AShareOrder.SELL and self.available_quantity(execution.code, execution.timestamp) < execution.quantity:
            raise ValueError("Execution exceeds sellable quantity")
        position = self.positions.setdefault(execution.code, ASharePosition(execution.code))
        position.apply_execution(execution)
        self.cash += execution.cashflow

    def apply_cash_flow(self, flow: CashFlow) -> None:
        balance = self.cash + float(flow.amount)
        if not math.isfinite(balance) or balance < 0:
            raise ValueError("Cash flow exceeds available cash or balance range")
        period = self.net_asset_value / self._period_start if self._period_start else 1.0
        self._growth *= period
        self.cash = balance
        self._period_start = self.net_asset_value
        self._funded = self._funded or self._period_start > 0

    def apply_ex_right(self, fact: Entitlement) -> None:
        action = fact.plan.action
        position = self.position(action.code)
        if isinstance(action, CashDividend):
            if not math.isfinite(self.receivable + fact.amount):
                raise ValueError("Dividend exceeds balance range")
            if position.quantity and fact.eligible:
                position.price = max(position.price - action.cash_per_share, 0.0)
            self.receivable += fact.amount
        elif fact.shares:
            if position.quantity != fact.eligible or position.locked:
                raise ValueError("Split requires unchanged record-date holdings and no outstanding issue")
            position.apply_split(action.ratio, fact.shares)

    def settle(self, fact: Entitlement) -> None:
        action = fact.plan.action
        if isinstance(action, CashDividend):
            self.receivable -= fact.amount
            self.cash += fact.amount
        elif fact.shares:
            self.positions[action.code].locked -= fact.shares
        self.entitlements.pop(fact.plan.key, None)
        self.corporate_actions[fact.plan.key] = fact

    def snapshot(self, timestamp: Any) -> Snapshot:
        return Snapshot(
            timestamp=cast(pd.Timestamp, pd.Timestamp(timestamp)),
            cash=self.cash,
            market_value=self.market_value,
            net_asset_value=self.net_asset_value,
            positions=sum(position.quantity > 0 for position in self.positions.values()),
            receivable=self.receivable,
        )

    def checkpoint(self, timestamp: Any) -> AShareStateSnapshot:
        return AShareStateSnapshot(
            timestamp=pd.Timestamp(timestamp),
            cash=self.cash,
            receivable=self.receivable,
            positions=tuple(
                (position.code, position.quantity, position.book_value, position.price, position.realized_pnl, position.locked)
                for position in self.positions.values()
            ),
        )


__all__ = ["AShareState"]
