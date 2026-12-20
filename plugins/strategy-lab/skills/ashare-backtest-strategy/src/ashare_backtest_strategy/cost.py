"""Explicit A-share fee and slippage policies."""

from __future__ import annotations

import math
from typing import Any

from .model import AShareOrder


class FixedRateCommission:
    def __init__(self, rate: float = 0.0003, min_commission: float = 5.0, stamp_duty: float | None = None) -> None:
        if stamp_duty is None:
            raise ValueError("stamp_duty must be explicitly configured")
        for name, value in (("rate", rate), ("min_commission", min_commission), ("stamp_duty", stamp_duty)):
            if not math.isfinite(float(value)) or float(value) < 0:
                raise ValueError(f"{name} must be finite and non-negative")
        self.rate, self.min_commission, self.stamp_duty = float(rate), float(min_commission), float(stamp_duty)

    def __call__(self, order: Any, price: float, quantity: float) -> float:
        amount = float(price) * float(quantity)
        commission = max(amount * self.rate, self.min_commission) if amount else 0.0
        if order.side == AShareOrder.SELL:
            commission += amount * self.stamp_duty
        return commission


class NoCommission:
    def __call__(self, order: Any, price: float, quantity: float) -> float:
        return 0.0


class VolumeShareSlippage:
    def __init__(self, *, bar_key: str = "base_price") -> None:
        self.bar_key = bar_key

    def __call__(self, order: Any, bar: dict[str, Any]) -> float:
        base = float(bar[self.bar_key])
        bound = float(bar.get("high" if order.side == AShareOrder.BUY else "low", base))
        volume = bar.get("volume")
        if volume is None or not math.isfinite(float(volume)) or float(volume) <= 0:
            return base
        quantity = float(bar.get("quantity", order.remaining))
        ratio = min(quantity, float(volume)) / float(volume)
        return base + (bound - base) * ratio


class NoSlippage:
    def __call__(self, order: Any, bar: dict[str, Any]) -> float:
        return float(bar["base_price"])


__all__ = ["FixedRateCommission", "NoCommission", "NoSlippage", "VolumeShareSlippage"]
