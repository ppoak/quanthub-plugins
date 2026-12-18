"""Event-driven A-share backtest orchestration."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from base_strategy import Event, EventEngine, EventJournal, Recorder

from .account import AShareAccount, AShareState
from .cost import NoCommission, NoSlippage
from .exchange import AShareExchange
from .handler import (
    CashDividendReducer,
    CashFlowReducer,
    ExecutionReducer,
    MarketCycleHandler,
    OrderFactReducer,
    OrderIntentHandler,
    OrderStatusReducer,
    SnapshotReducer,
    SnapshotHandler,
    StockSplitReducer,
    StrategyBarHandler,
    ValuationReducer,
)
from .ledger import AShareLedger
from .model import (
    AShareExecution,
    AShareOrder,
    CashDividend,
    OrderFact,
    OrderIntent,
    Snapshot,
    StockSplit,
)
from .provider import IterableAshareProvider, MarketBarProvider


@dataclass(slots=True)
class BacktestResult:
    """Materialized projections after the shared event engine finishes."""

    account: AShareAccount
    ledger: AShareLedger
    journal: EventJournal
    trace: list[Event]

    @property
    def final_cash(self) -> float:
        return self.account.cash

    @property
    def final_nav(self) -> float:
        return self.account.net_asset_value

    def evaluate(self) -> dict[str, float | int]:
        turnover = sum(execution.quantity * execution.price for execution in self.ledger.executions)
        external_cash_flow = sum(flow.amount for flow in self.ledger.cash_flows)
        adjusted_final_nav = self.final_nav - external_cash_flow
        return {
            "initial_cash": self.account.init_cash,
            "final_cash": self.final_cash,
            "final_nav": self.final_nav,
            "external_cash_flow": external_cash_flow,
            "return": adjusted_final_nav / self.account.init_cash - 1.0 if self.account.init_cash else 0.0,
            "orders": len(self.ledger.orders),
            "executions": len(self.ledger.executions),
            "turnover": turnover,
            "snapshots": len(self.ledger.snapshots),
            "corporate_actions": len(self.ledger.corporate_actions),
        }


class _TraceRecorder(Recorder):
    def __init__(self, trace: list[Event]) -> None:
        self.trace = trace

    def on_event(self, event: Event, context: Any) -> None:
        if event.event_type in {"MARKET_BAR", "STRATEGY_BAR", "VALUATION"}:
            return
        self.trace.append(event)


class _JournalProjection(Recorder):
    def __init__(self, result: BacktestResult, exchange: AShareExchange) -> None:
        self.result = result
        self.exchange = exchange

    def on_recorded(self, event: Event, context: Any) -> None:
        payload = event.payload
        if event.event_type in {"ORDER_ACCEPTED", "ORDER_REJECTED"}:
            order = context.state.orders.get(payload.intent.order_id)
            if order is not None:
                self.result.ledger.apply_order(order)
        elif event.event_type == "ORDER_STATUS":
            order = context.state.orders.get(payload.order_id)
            if order is not None:
                self.result.ledger.apply_order(order)
        elif event.event_type == "EXECUTION":
            self.result.ledger.apply_execution(payload)
        elif event.event_type == "SNAPSHOT":
            self.result.ledger.apply_snapshot(payload)
        elif event.event_type in {"CASH_DIVIDEND", "STOCK_SPLIT"}:
            self.result.ledger.apply_action(payload)
        elif event.event_type == "CASH_FLOW":
            self.result.ledger.apply_cash_flow(payload)


class AShareBacktest:
    """Run market, strategy, timer, and external events through one engine."""

    def __init__(
        self,
        bars: Iterable[tuple[Any, pd.DataFrame]],
        *,
        strategy: Any | None,
        initial_cash: float,
        account_id: str = "backtest",
        lot_size: int = 100,
        enforce_t1: bool = True,
        commission: Any | None = None,
        slippage: Any | None = None,
        external_events: Iterable[Event] = (),
    ) -> None:
        self.account = AShareAccount(
            account_id=account_id,
            init_cash=initial_cash,
            lot_size=lot_size,
            enforce_t1=enforce_t1,
        )
        self.state = AShareState(account=self.account)
        self.strategy = strategy
        self.exchange = AShareExchange(
            self.account,
            commission=commission if commission is not None else NoCommission(),
            slippage=slippage or NoSlippage(),
        )
        self.bars = bars
        self.external_events = external_events
        self._order_number = 0
        self._engine: EventEngine | None = None
        self._result: BacktestResult | None = None

    def add_source(self, source: Any) -> Any:
        self._ensure_engine().add_source(source)
        return source

    def subscribe(self, event_type: str, handler: Any) -> Any:
        def invoke(event: Event, context: Any) -> Any:
            from .handler import AShareContext

            return handler(event, AShareContext(event, context, self))

        return self._ensure_engine().subscribe(event_type, invoke)

    def create_order_event(
        self,
        timestamp: Any,
        code: str,
        side: str,
        quantity: float,
        *,
        execution_type: str = AShareOrder.MARKET,
        limit_price: float | None = None,
        trigger_price: float | None = None,
        valid_until: Any | None = None,
        meta: dict[str, Any] | None = None,
    ) -> Event:
        self._order_number += 1
        intent = OrderIntent(
            order_id=f"order:{self._order_number}",
            account_id=self.account.account_id,
            timestamp=pd.Timestamp(timestamp),
            side=side,
            code=code,
            quantity=quantity,
            execution_type=execution_type,
            limit_price=limit_price,
            trigger_price=trigger_price,
            valid_until=valid_until,
            client_id="strategy",
            meta=tuple(sorted((meta or {}).items())),
        )
        return self.order_intent_event(intent)

    def order_intent_event(self, intent: OrderIntent) -> Event:
        return Event(
            "ORDER_INTENT",
            intent.timestamp,
            intent,
            source_id="strategy",
            event_id=f"intent:{intent.order_id}",
        )

    def accept_intent_event(self, intent: OrderIntent, timestamp: Any) -> Event:
        fact, _ = self.exchange.accept(intent)
        event_type = "ORDER_ACCEPTED" if fact.status == AShareOrder.ACCEPTED else "ORDER_REJECTED"
        return Event(
            event_type,
            pd.Timestamp(timestamp),
            fact,
            source_id="exchange",
            event_id=f"order:{intent.order_id}:{event_type}",
            record=True,
        )

    def _ensure_engine(self) -> EventEngine:
        if self._engine is not None:
            return self._engine
        journal = EventJournal()
        trace: list[Event] = []
        result = BacktestResult(self.account, AShareLedger(self.account), journal, trace)
        self._result = result
        engine = EventEngine(
            state=self.state,
            journal=journal,
            services={"exchange": self.exchange},
        )
        self._engine = engine
        engine.add_recorder(_TraceRecorder(trace))
        engine.add_recorder(_JournalProjection(result, self.exchange))
        engine.subscribe("MARKET_BAR", MarketCycleHandler(self))
        engine.subscribe("STRATEGY_BAR", StrategyBarHandler(self))
        engine.subscribe("STRATEGY_BAR", SnapshotHandler(self))
        engine.subscribe("ORDER_INTENT", OrderIntentHandler(self))
        engine.add_reducer("ORDER_ACCEPTED", OrderFactReducer("ORDER_ACCEPTED"))
        engine.add_reducer("ORDER_REJECTED", OrderFactReducer("ORDER_REJECTED"))
        engine.add_reducer("ORDER_STATUS", OrderStatusReducer())
        engine.add_reducer("EXECUTION", ExecutionReducer())
        engine.add_reducer("VALUATION", ValuationReducer())
        engine.add_reducer("SNAPSHOT", SnapshotReducer())
        engine.add_reducer("CASH_DIVIDEND", CashDividendReducer())
        engine.add_reducer("STOCK_SPLIT", StockSplitReducer())
        engine.add_reducer("CASH_FLOW", CashFlowReducer())
        engine.add_source(MarketBarProvider(self.bars))
        if self.external_events is not None:
            engine.add_source(IterableAshareProvider(self.external_events))
        return engine

    def run(self, *, start: Any | None = None, end: Any | None = None) -> BacktestResult:
        engine = self._ensure_engine()
        engine.run(start=start, end=end)
        if self._result is None:
            raise RuntimeError("Backtest result was not initialized")
        return self._result

    @classmethod
    def replay(
        cls,
        journal: EventJournal,
        *,
        initial_cash: float,
        account_id: str | None = None,
        lot_size: int = 100,
        enforce_t1: bool = True,
        commission: Any | None = None,
    ) -> BacktestResult:
        if account_id is None:
            account_id = next(
                (
                    event.payload.intent.account_id
                    for event in journal.events
                    if isinstance(event.payload, OrderFact)
                ),
                next(
                    (
                        event.payload.account_id
                        for event in journal.events
                        if isinstance(event.payload, AShareExecution)
                    ),
                    next(
                        (
                            event.payload.account_id
                            for event in journal.events
                            if hasattr(event.payload, "account_id")
                            and event.event_type == "CASH_FLOW"
                        ),
                        "replay",
                    ),
                ),
            )
        replay = cls(
            (),
            strategy=None,
            initial_cash=initial_cash,
            account_id=account_id,
            lot_size=lot_size,
            enforce_t1=enforce_t1,
            commission=commission,
            external_events=list(journal.events),
        )
        return replay.run()


__all__ = ["AShareBacktest", "BacktestResult"]
