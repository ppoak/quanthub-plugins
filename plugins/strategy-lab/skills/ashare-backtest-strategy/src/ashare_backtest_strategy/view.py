"""Immutable strategy views over A-share state."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from .model import ASharePosition
from .state import AShareState


@dataclass(frozen=True, slots=True)
class PositionView:
    code: str
    quantity: float
    price: float
    book_value: float
    realized_pnl: float
    locked: int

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


@dataclass(frozen=True, slots=True)
class StateView:
    _state: AShareState
    _now: Any

    @property
    def now(self):
        return self._now

    @property
    def account_id(self) -> str:
        return self._state.account_id

    @property
    def cash(self) -> float:
        return self._state.available_cash()

    @property
    def receivable(self) -> float:
        return self._state.receivable

    @property
    def market_value(self) -> float:
        return self._state.market_value

    @property
    def net_asset_value(self) -> float:
        return self._state.net_asset_value

    @property
    def positions(self):
        return MappingProxyType({code: PositionView.of(position) for code, position in self._state.positions.items()})

    def position(self, code: str) -> PositionView:
        return PositionView.of(self._state.position(code))

    def available_quantity(self, code: str) -> float:
        return self._state.available_quantity(code, self._now)

    @property
    def orders(self):
        return MappingProxyType({
            order_id: OrderView(order_id, order.code, order.side, order.quantity, order.filled, order.status)
            for order_id, order in self._state.orders.items()
        })


__all__ = ["OrderView", "PositionView", "StateView"]
