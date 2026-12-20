"""A-share result recorder and export projection."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

import pandas as pd
from base_strategy import Event, Recorder

from .action import Entitlement
from .model import AShareExecution, AShareOrder, CashFlow, Snapshot
from .state import AShareState


class AShareRecorder(Recorder):
    def __init__(self, state: AShareState) -> None:
        self._state = state
        self.executions: list[AShareExecution] = []
        self.snapshots: list[Snapshot] = []
        self._execution_ids: set[str] = set()
        self._snapshot_ids: set[str] = set()

    @property
    def orders(self) -> list[AShareOrder]:
        return list(self._state.orders.values())

    @property
    def corporate_actions(self) -> list[Entitlement]:
        return list(self._state.corporate_actions.values())

    @property
    def cash_flows(self) -> list[CashFlow]:
        return [flow for _, flow in self._state.cash_flows.values()]

    def on_recorded(self, event: Event, context: object) -> None:
        if event.event_type == "EXECUTION":
            execution = event.payload
            if execution.execution_id not in self._execution_ids:
                self._execution_ids.add(execution.execution_id)
                self.executions.append(execution)
        elif event.event_type == "SNAPSHOT":
            if event.event_id not in self._snapshot_ids:
                self._snapshot_ids.add(event.event_id)
                self.snapshots.append(event.payload)

    def on_event(self, event: Event, context: object) -> None:
        return None

    def orders_frame(self) -> pd.DataFrame:
        columns = ["order_id", "account_id", "created_at", "side", "code", "quantity", "filled", "status", "executed_price", "commission", "reason"]
        return pd.DataFrame([
            {"order_id": o.order_id, "account_id": o.account_id, "created_at": o.created_at, "side": o.side, "code": o.code,
             "quantity": o.quantity, "filled": o.filled, "status": o.status, "executed_price": o.executed_price,
             "commission": o.commission, "reason": o.reason}
            for o in self.orders
        ], columns=columns)

    def executions_frame(self) -> pd.DataFrame:
        columns = ["execution_id", "order_id", "account_id", "timestamp", "side", "code", "quantity", "price", "commission", "cashflow"]
        return pd.DataFrame([
            {"execution_id": e.execution_id, "order_id": e.order_id, "account_id": e.account_id, "timestamp": e.timestamp,
             "side": e.side, "code": e.code, "quantity": e.quantity, "price": e.price, "commission": e.commission, "cashflow": e.cashflow}
            for e in self.executions
        ], columns=columns)

    def snapshots_frame(self) -> pd.DataFrame:
        columns = ["timestamp", "cash", "market_value", "net_asset_value", "positions", "receivable"]
        return pd.DataFrame([asdict(snapshot) for snapshot in self.snapshots], columns=columns)

    def actions_frame(self) -> pd.DataFrame:
        columns = ["timestamp", "record_at", "ex_at", "settle_at", "code", "action", "action_id", "eligible", "amount", "shares", "cash_per_share", "tax_rate", "ratio"]
        rows = []
        for fact in self.corporate_actions:
            action = fact.plan.action
            rows.append({"timestamp": fact.plan.ex_at, "record_at": fact.plan.record_at, "ex_at": fact.plan.ex_at, "settle_at": fact.plan.settle_at,
                         "code": action.code, "action": type(action).__name__, "action_id": action.action_id,
                         "eligible": fact.eligible, "amount": fact.amount, "shares": fact.shares,
                         "cash_per_share": getattr(action, "cash_per_share", None), "tax_rate": getattr(action, "tax_rate", None),
                         "ratio": getattr(action, "ratio", None)})
        return pd.DataFrame(rows, columns=columns)

    def cash_flows_frame(self) -> pd.DataFrame:
        columns = ["timestamp", "flow_id", "account_id", "amount"]
        return pd.DataFrame(
            [
                {"timestamp": timestamp, **asdict(flow)}
                for timestamp, flow in self._state.cash_flows.values()
            ],
            columns=columns,
        )

    def export(self, directory: str | Path) -> list[Path]:
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        frames = {"orders": self.orders_frame(), "executions": self.executions_frame(), "snapshots": self.snapshots_frame(), "corporate_actions": self.actions_frame(), "cash_flows": self.cash_flows_frame()}
        result = []
        for name, frame in frames.items():
            target = path / f"{name}.csv"
            frame.to_csv(target, index=False)
            result.append(target)
        return result

__all__ = ["AShareRecorder"]
