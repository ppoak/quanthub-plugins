"""Strategy-facing A-share order intent factory."""

from __future__ import annotations

from typing import Any

from .model import AShareOrder, OrderIntent


class AShareClient:
    """Create strategy intents; the event engine performs acceptance and matching."""

    def __init__(self, *, client_id: str = "strategy", account_id: str = "backtest") -> None:
        if not client_id:
            raise ValueError("client_id is required")
        self.client_id = str(client_id)
        self.account_id = str(account_id)
        self._sequence = 0

    def intent(
        self,
        code: str,
        quantity: float,
        *,
        side: str,
        timestamp: Any,
        execution_type: str = AShareOrder.MARKET,
        limit_price: float | None = None,
        trigger_price: float | None = None,
        valid_until: Any | None = None,
        meta: dict[str, Any] | None = None,
    ) -> OrderIntent:
        self._sequence += 1
        return OrderIntent(
            order_id=f"client:{self.client_id}:{self._sequence}",
            account_id=self.account_id,
            timestamp=timestamp,
            side=side,
            code=code,
            quantity=float(quantity),
            execution_type=execution_type,
            limit_price=limit_price,
            trigger_price=trigger_price,
            valid_until=valid_until,
            client_id=self.client_id,
            meta=tuple(sorted((meta or {}).items())),
        )

    def buy(self, code: str, quantity: float, *, timestamp: Any, **kwargs: Any) -> OrderIntent:
        return self.intent(code, quantity, side=AShareOrder.BUY, timestamp=timestamp, **kwargs)

    def sell(self, code: str, quantity: float, *, timestamp: Any, **kwargs: Any) -> OrderIntent:
        return self.intent(code, quantity, side=AShareOrder.SELL, timestamp=timestamp, **kwargs)


__all__ = ["AShareClient"]
