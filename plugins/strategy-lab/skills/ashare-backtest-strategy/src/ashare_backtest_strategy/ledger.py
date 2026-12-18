"""Confirmed A-share facts and export projections."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from .account import AShareAccount
from .action import Entitlement
from .model import (
    AShareExecution,
    AShareOrder,
    CashDividend,
    CashFlow,
    Snapshot,
)


class AShareLedger:
    """Idempotent projections of confirmed orders, fills, snapshots, and actions."""

    def __init__(self, account: AShareAccount) -> None:
        self.account = account
        self.orders: list[AShareOrder] = []
        self.executions: list[AShareExecution] = []
        self.snapshots: list[Snapshot] = []
        self.corporate_actions: list[Entitlement] = []
        self.cash_flows: list[CashFlow] = []
        self._order_ids: set[str] = set()
        self._execution_ids: set[str] = set()
        self._flow_times: dict[str, pd.Timestamp] = {}

    def apply_order(self, order: AShareOrder) -> None:
        if order.order_id not in self._order_ids:
            self._order_ids.add(order.order_id)
            self.orders.append(order)

    def apply_execution(self, execution: AShareExecution) -> None:
        if execution.execution_id not in self._execution_ids:
            self._execution_ids.add(execution.execution_id)
            self.executions.append(execution)

    def apply_snapshot(self, snapshot: Snapshot) -> None:
        if not self.snapshots or self.snapshots[-1] != snapshot:
            self.snapshots.append(snapshot)

    def apply_cash_flow(self, timestamp: pd.Timestamp, flow: CashFlow) -> None:
        if flow.flow_id not in self._flow_times:
            self._flow_times[flow.flow_id] = timestamp
            self.cash_flows.append(flow)

    def snapshot(self) -> pd.DataFrame:
        return self.snapshots_frame()

    def orders_frame(self) -> pd.DataFrame:
        return pd.DataFrame(
            [
                {
                    "order_id": order.order_id,
                    "account_id": order.account_id,
                    "created_at": order.created_at,
                    "code": order.code,
                    "side": order.side,
                    "quantity": order.quantity,
                    "filled": order.filled,
                    "status": order.status,
                    "commission": order.commission,
                    "reason": order.reason,
                }
                for order in self.orders
            ],
            columns=["order_id", "account_id", "created_at", "code", "side", "quantity", "filled", "status", "commission", "reason"],
        )

    def executions_frame(self) -> pd.DataFrame:
        return pd.DataFrame(
            [
                {
                    "execution_id": execution.execution_id,
                    "order_id": execution.order_id,
                    "timestamp": execution.timestamp,
                    "code": execution.code,
                    "side": execution.side,
                    "quantity": execution.quantity,
                    "price": execution.price,
                    "commission": execution.commission,
                }
                for execution in self.executions
            ],
            columns=["execution_id", "order_id", "timestamp", "code", "side", "quantity", "price", "commission"],
        )

    def snapshots_frame(self) -> pd.DataFrame:
        return pd.DataFrame(
            [
                {
                    "timestamp": snapshot.timestamp,
                    "cash": snapshot.cash,
                    "receivable": snapshot.receivable,
                    "market_value": snapshot.market_value,
                    "net_asset_value": snapshot.net_asset_value,
                    "positions": snapshot.positions,
                }
                for snapshot in self.snapshots
            ],
            columns=["timestamp", "cash", "receivable", "market_value", "net_asset_value", "positions"],
        )

    def actions_frame(self) -> pd.DataFrame:
        rows: list[dict[str, Any]] = []
        for fact in self.corporate_actions:
            action = fact.plan.action
            row: dict[str, Any] = {
                "timestamp": fact.plan.settle_at,
                "record_at": fact.plan.record_at,
                "ex_at": fact.plan.ex_at,
                "code": action.code,
                "action": type(action).__name__,
                "action_id": action.action_id or fact.plan.key,
                "eligible": fact.eligible,
                "amount": fact.amount,
                "shares": fact.shares,
            }
            if isinstance(action, CashDividend):
                row.update(cash_per_share=action.cash_per_share, tax_rate=action.tax_rate)
            else:
                row["ratio"] = action.ratio
            rows.append(row)
        return pd.DataFrame(rows, columns=[
            "timestamp", "record_at", "ex_at", "code", "action", "action_id",
            "eligible", "amount", "shares", "cash_per_share", "tax_rate", "ratio",
        ])

    def export(self, directory: str | Path) -> tuple[Path, ...]:
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        frames = {
            "orders.csv": self.orders_frame(),
            "executions.csv": self.executions_frame(),
            "snapshots.csv": self.snapshots_frame(),
            "corporate_actions.csv": self.actions_frame(),
            "cash_flows.csv": pd.DataFrame(
                [
                    {
                        "timestamp": self._flow_times[flow.flow_id],
                        "flow_id": flow.flow_id,
                        "account_id": flow.account_id,
                        "amount": flow.amount,
                    }
                    for flow in self.cash_flows
                ],
                columns=["timestamp", "flow_id", "account_id", "amount"],
            ),
        }
        paths: list[Path] = []
        for name, frame in frames.items():
            path = directory / name
            frame.to_csv(path, index=False)
            paths.append(path)
        return tuple(paths)


__all__ = ["AShareLedger"]
