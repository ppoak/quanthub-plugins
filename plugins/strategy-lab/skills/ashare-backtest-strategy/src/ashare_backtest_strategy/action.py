"""Record-date entitlements and non-trade corporate action settlement."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from math import isfinite
from typing import Any

import pandas as pd
from base_strategy import BaseEventReducer, Event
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
        action = self.action
        identity = action.action_id or self.record_at.isoformat()
        return f"{type(action).__name__}:{action.code}:{identity}"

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


def entitlement_event(
    record_at: Any,
    action: CashDividend | StockSplit,
    *,
    ex_at: Any,
    settle_at: Any,
    sequence: int | None = None,
) -> Event:
    """Register eligibility at the record close; never infer missing action dates."""
    if not isinstance(action, (CashDividend, StockSplit)):
        raise TypeError("Only cash dividends and forward stock splits are supported")
    record, ex, settle = time_bound(record_at), time_bound(ex_at), time_bound(settle_at)
    if record is None or ex is None or settle is None or record.date() >= ex.date() or ex > settle:
        raise ValueError("Expected a record day before the ex day and settlement at or after ex time")
    return Event("REGISTER_ACTION", record, ActionPlan(action, record, ex, settle),
                 sequence=sequence, source_id="corporate_action")


def action_event(kind: str, time: pd.Timestamp, fact: Entitlement) -> Event:
    return Event(kind, time, fact, source_id="corporate_action",
                 event_id=f"action:{kind}:{fact.plan.key}", record=True)


class ActionReducer(BaseEventReducer):
    """Apply confirmed rights without changing cash availability before payment."""

    def reduce(self, event: Event, context: Any) -> None:
        state = context.state
        account = state.account
        kind = event.event_type
        immediate = kind in {"CASH_DIVIDEND", "STOCK_SPLIT"}
        if immediate:
            action = event.payload
            plan = ActionPlan(action, event.timestamp, event.timestamp, event.timestamp)
            if plan.key in state.corporate_actions:
                return
            if plan.key in state.entitlements:
                raise ValueError(f"Action already registered: {plan.key}")
            fact = plan.confirm(account.position(action.code).quantity)
        else:
            fact = event.payload
            plan = fact.plan
            action = plan.action
            if kind == "ENTITLEMENT":
                if event.timestamp != plan.record_at or fact != plan.confirm(account.position(action.code).quantity):
                    raise ValueError(f"Invalid record-date holding: {plan.key}")
                state.entitlements[plan.key] = fact
                return
            if state.entitlements.get(plan.key) != fact:
                raise ValueError(f"Missing record-date entitlement: {plan.key}")
        if immediate or kind == "EX_RIGHT":
            if event.timestamp != plan.ex_at:
                raise ValueError(f"Invalid ex time: {plan.key}")
            if isinstance(action, CashDividend):
                account.accrue_dividend(action, fact.eligible, fact.amount)
            elif fact.shares:
                position = account.position(action.code)
                if position.quantity != fact.eligible or position.locked:
                    raise ValueError("Split requires unchanged record-date holdings and no outstanding issue")
                position.apply_split(action.ratio, fact.shares)
            if not immediate:
                return
        if event.timestamp != plan.settle_at:
            raise ValueError(f"Invalid settlement time: {plan.key}")
        if isinstance(action, CashDividend):
            account.receivable -= fact.amount
            account.cash += fact.amount
        elif fact.shares:
            account.position(action.code).locked -= fact.shares
        state.entitlements.pop(plan.key, None)
        state.corporate_actions[plan.key] = fact
