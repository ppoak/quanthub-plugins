"""Read-only strategy views; materialize position and order data only on demand."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from .account import AShareAccount, AShareState
from .model import ASharePosition


@dataclass(frozen=True, slots=True)
class PositionView:
    code: str
    quantity: float
    price: float
    book_value: float
    realized_pnl: float
    locked: int

    @property
    def shares_held(self) -> float:
        return self.quantity

    @property
    def market_value(self) -> float:
        return self.quantity * self.price

    @classmethod
    def of(cls, position: ASharePosition) -> PositionView:
        return cls(position.code, position.quantity, position.price, position.book_value, position.realized_pnl, position.locked)


@dataclass(frozen=True, slots=True)
class OrderView:
    order_id: str
    code: str
    side: str
    quantity: float
    filled: float
    status: str


@dataclass(frozen=True)
class AccountView:
    _account: AShareAccount
    _now: Any

    @property
    def account_id(self) -> str:
        return self._account.account_id

    @property
    def cash(self) -> float:
        return self._account.cash

    @property
    def receivable(self) -> float:
        return self._account.receivable

    @property
    def market_value(self) -> float:
        return self._account.market_value

    @property
    def net_asset_value(self) -> float:
        return self._account.net_asset_value

    @property
    def positions(self):
        return MappingProxyType({k: PositionView.of(p) for k, p in self._account.positions.items()})

    def position(self, code: str) -> PositionView:
        return PositionView.of(self._account.position(code))

    def available_quantity(self, code: str) -> float:
        return self._account.available_quantity(code, self._now)


@dataclass(frozen=True, slots=True)
class StateView:
    _state: AShareState
    _now: Any

    @property
    def account(self) -> AccountView:
        return AccountView(self._state.account, self._now)

    @property
    def orders(self):
        return MappingProxyType({
            k: OrderView(k, o.code, o.side, o.quantity, o.filled, o.status)
            for k, o in self._state.orders.items()
        })

    @property
    def executions(self):
        return tuple(self._state.executions)

    @property
    def snapshots(self):
        return tuple(self._state.snapshots)
