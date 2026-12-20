"""A-share corporate action facts and event constructors."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from math import isfinite
from typing import Any

import pandas as pd
from base_strategy import Event
from base_strategy.provider import time_bound

from .model import CashDividend, StockSplit


@dataclass(frozen=True, slots=True)
class ActionPlan:
    action: CashDividend | StockSplit
    record_at: pd.Timestamp
    ex_at: pd.Timestamp
    settle_at: pd.Timestamp

    @property
    def key(self) -> str:
        identity = self.action.action_id or self.record_at.isoformat()
        return f"{type(self.action).__name__}:{self.action.code}:{identity}"

    def confirm(self, eligible: float) -> Entitlement:
        if isinstance(self.action, CashDividend):
            amount = eligible * self.action.net_per_share
            if not isfinite(amount):
                raise ValueError("Dividend amount must be finite")
            return Entitlement(self, eligible, amount, 0)
        extra = Decimal(str(eligible)) * (Decimal(str(self.action.ratio)) - 1)
        if extra != extra.to_integral_value():
            raise ValueError("A fractional share requires an explicit settlement policy")
        return Entitlement(self, eligible, 0.0, int(extra))


@dataclass(frozen=True, slots=True)
class Entitlement:
    plan: ActionPlan
    eligible: float
    amount: float
    shares: int


def entitlement_event(record_at: Any, action: CashDividend | StockSplit, *, ex_at: Any, settle_at: Any, sequence: int | None = None) -> Event:
    if not isinstance(action, (CashDividend, StockSplit)):
        raise TypeError("Only cash dividends and forward stock splits are supported")
    record, ex, settle = time_bound(record_at), time_bound(ex_at), time_bound(settle_at)
    if record is None or ex is None or settle is None or record >= ex or ex > settle:
        raise ValueError("Expected a record day before the ex day and settlement at or after ex time")
    plan = ActionPlan(action, record, ex, settle)
    return Event(
        "REGISTER_ACTION", record, plan, sequence=sequence, source_id="corporate_action",
        event_id=f"action:register:{plan.key}", record=True,
    )


def action_event(kind: str, timestamp: pd.Timestamp, fact: Entitlement, *, sequence: int | None = None) -> Event:
    return Event(kind, timestamp, fact, sequence=sequence, source_id="corporate_action", event_id=f"action:{kind}:{fact.plan.key}", record=True)


__all__ = ["ActionPlan", "Entitlement", "action_event", "entitlement_event"]
