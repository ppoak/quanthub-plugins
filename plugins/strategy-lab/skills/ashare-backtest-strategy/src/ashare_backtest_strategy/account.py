"""A-share account state updated by confirmed event reducers."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from .action import Entitlement
from .model import (
    AShareExecution,
    AShareOrder,
    ASharePosition,
    CashDividend,
    CashFlow,
    Snapshot,
)


class AShareAccount:
    """Cash and FIFO positions for one deterministic simulation account."""

    def __init__(
        self,
        *,
        account_id: str,
        init_cash: float = 0.0,
        lot_size: int = 100,
        enforce_t1: bool = True,
    ) -> None:
        if not account_id:
            raise ValueError("account_id is required")
        if not math.isfinite(float(init_cash)) or float(init_cash) < 0:
            raise ValueError("init_cash must be finite and non-negative")
        if int(lot_size) <= 0:
            raise ValueError("lot_size must be positive")
        self.account_id = str(account_id)
        self.init_cash = float(init_cash)
        self.cash = float(init_cash)
        self.receivable = 0.0
        self.lot_size = int(lot_size)
        self.enforce_t1 = bool(enforce_t1)
        self.positions: dict[str, ASharePosition] = {}
        self._period_start = self.cash
        self._growth = 1.0
        self._funded = self.cash > 0

    def _period_growth(self) -> float:
        return self.net_asset_value / self._period_start if self._period_start else 1.0

    @property
    def time_weighted_return(self) -> float | None:
        return self._growth * self._period_growth() - 1.0 if self._funded else None

    def apply_cash_flow(self, flow: CashFlow) -> None:
        balance = self.cash + flow.amount
        if not math.isfinite(balance) or balance < 0:
            raise ValueError("Cash flow exceeds available cash or balance range")
        self._growth *= self._period_growth()
        self.cash = balance
        self._period_start = self.net_asset_value
        self._funded = self._funded or self._period_start > 0

    @property
    def available_cash(self) -> float:
        return self.cash

    @property
    def book_value(self) -> float:
        return sum(position.book_value for position in self.positions.values())

    @property
    def market_value(self) -> float:
        return sum(position.market_value for position in self.positions.values())

    @property
    def net_asset_value(self) -> float:
        return self.cash + self.market_value + self.receivable

    @property
    def realized_pnl(self) -> float:
        return sum(position.realized_pnl for position in self.positions.values())

    @property
    def unrealized_pnl(self) -> float:
        return sum(position.unrealized_pnl for position in self.positions.values())

    def position(self, code: str) -> ASharePosition:
        if not code:
            raise ValueError("code must not be empty")
        code = str(code)
        return self.positions.get(code, ASharePosition(code=code))

    def _ensure_position(self, code: str) -> ASharePosition:
        if not code:
            raise ValueError("code must not be empty")
        code = str(code)
        return self.positions.setdefault(code, ASharePosition(code=code))

    def round_lot_down(self, quantity: float) -> int:
        if not math.isfinite(float(quantity)):
            return 0
        quantity = int(float(quantity))
        return max(quantity // self.lot_size * self.lot_size, 0)

    def available_quantity(self, code: str, timestamp: Any) -> float:
        position = self.positions.get(str(code))
        if position is None:
            return 0.0
        return position.available_quantity(timestamp, enforce_t1=self.enforce_t1)

    def apply_execution(self, execution: AShareExecution) -> None:
        if execution.account_id != self.account_id:
            raise ValueError(f"Execution account does not match: {execution.account_id}")
        if execution.cashflow + self.cash < -1e-9 or not math.isfinite(self.cash + execution.cashflow):
            raise ValueError("Execution exceeds available cash")
        if execution.side == AShareOrder.SELL and self.available_quantity(execution.code, execution.timestamp) < execution.quantity:
            raise ValueError("Execution exceeds sellable quantity")
        self.cash += execution.cashflow
        self._ensure_position(execution.code).apply_execution(execution)

    def update_prices(self, prices: Any) -> None:
        for code, position in self.positions.items():
            if position.quantity <= 0:
                continue
            value = prices.get(code, None)
            if value is None:
                continue
            value = float(value)
            if math.isfinite(value) and value > 0:
                position.update_price(value)

    def accrue_dividend(self, action: CashDividend, eligible: float, amount: float) -> None:
        if not math.isfinite(self.receivable + amount) or not math.isfinite(self.cash + amount):
            raise ValueError("Dividend exceeds balance range")
        position = self.positions.get(action.code)
        if position is not None and position.quantity and eligible:
            # Rebase a stale mark until an unadjusted ex-day quote replaces it.
            price = position.price - action.cash_per_share * eligible / position.quantity
            if price <= 0:
                raise ValueError("Dividend requires a positive ex-dividend reference price")
            position.price = price
        self.receivable += amount

    def snapshot(self, timestamp: Any) -> Snapshot:
        return Snapshot(
            timestamp=timestamp,
            cash=self.cash,
            market_value=self.market_value,
            net_asset_value=self.net_asset_value,
            positions=sum(position.shares_held > 0 for position in self.positions.values()),
            receivable=self.receivable,
        )

    def __repr__(self) -> str:
        return (
            f"AShareAccount({self.account_id}, cash={self.cash:.2f}, "
            f"market_value={self.market_value:.2f}, nav={self.net_asset_value:.2f})"
        )


@dataclass(slots=True)
class AShareState:
    """Engine-owned state mutated only by A-share reducers."""

    account: AShareAccount
    orders: dict[str, AShareOrder] = field(default_factory=dict)
    executions: list[AShareExecution] = field(default_factory=list)
    snapshots: list[Snapshot] = field(default_factory=list)
    entitlements: dict[str, Entitlement] = field(default_factory=dict)
    corporate_actions: dict[str, Entitlement] = field(default_factory=dict)
    cash_flows: dict[str, CashFlow] = field(default_factory=dict)
    valuations: list[pd.Timestamp] = field(default_factory=list)


__all__ = ["AShareAccount", "AShareState"]
