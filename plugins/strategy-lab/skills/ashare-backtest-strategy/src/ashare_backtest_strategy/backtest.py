"""Event-driven A-share backtest orchestration."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import pandas as pd
from base_strategy import Event, EventEngine, EventJournal, Recorder

from .account import AShareAccount, AShareState
from .cost import NoCommission, NoSlippage
from .exchange import AShareExchange
from .handler import (
    AShareContext,
    CashDividendReducer,
    CashFlowReducer,
    ExecutionReducer,
    MarketCycleHandler,
    OrderFactReducer,
    OrderIntentHandler,
    OrderStatusReducer,
    SnapshotHandler,
    SnapshotReducer,
    StockSplitReducer,
    StrategyBarHandler,
    ValuationReducer,
)
from .ledger import AShareLedger
from .model import AShareOrder, OrderFact, OrderIntent
from .provider import ContinuationSource, IterableAshareProvider, MarketBarProvider


@dataclass(slots=True)
class AShareJournal(EventJournal):
    """Account identity and schedule boundary for a completed run."""

    account_id: str = "backtest"
    initial_cash: float = 0.0
    lot_size: int = 100
    enforce_t1: bool = True
    through: pd.Timestamp | None = None
    order_number: int = 0


@dataclass(slots=True)
class BacktestResult:
    """Materialized projections after the shared event engine finishes."""

    account: AShareAccount
    ledger: AShareLedger
    journal: AShareJournal
    trace: list[Event]

    @property
    def final_cash(self) -> float:
        return self.account.cash

    @property
    def final_nav(self) -> float:
        return self.account.net_asset_value

    def evaluate(self) -> dict[str, float | int | None]:
        turnover = sum(execution.quantity * execution.price for execution in self.ledger.executions)
        external_cash_flow = sum(flow.amount for flow in self.ledger.cash_flows)
        return {
            "initial_cash": self.account.init_cash,
            "final_cash": self.final_cash,
            "final_nav": self.final_nav,
            "external_cash_flow": external_cash_flow,
            "return": self.account.time_weighted_return,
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
        if event.event_type in {"MARKET_BAR", "MATCH_BAR", "STRATEGY_BAR", "CLOSE_BAR", "VALUATION"}:
            return
        self.trace.append(event)


class _JournalProjection(Recorder):
    def __init__(self, result: BacktestResult) -> None:
        self.result = result

    def on_recorded(self, event: Event, context: Any) -> None:
        payload = event.payload
        if event.event_type in {"ORDER_ACCEPTED", "ORDER_REJECTED"}:
            order = context.state.orders.get(payload.intent.order_id)
            if order is not None:
                self.result.ledger.apply_order(order)
        elif event.event_type == "EXECUTION":
            self.result.ledger.apply_execution(payload)
        elif event.event_type == "SNAPSHOT":
            self.result.ledger.apply_snapshot(payload)
        elif event.event_type in {"CASH_DIVIDEND", "STOCK_SPLIT"}:
            self.result.ledger.apply_action(payload)
        elif event.event_type == "CASH_FLOW":
            self.result.ledger.apply_cash_flow(event.timestamp, payload)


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
        self._intents: dict[str, OrderIntent] = {}
        self._history: AShareJournal | None = None
        self._engine: EventEngine | None = None
        self._result: BacktestResult | None = None

    def add_source(self, source: Any) -> Any:
        engine = self._ensure_engine()
        if self._history is not None and self._history.through is not None:
            source = ContinuationSource(source, self._history.through)
        engine.add_source(source)
        return source

    def subscribe(self, event_type: str, handler: Any) -> Any:
        def invoke(event: Event, context: Any) -> Any:
            if self._history is not None and self._history.through is not None and event.timestamp <= self._history.through:
                return None
            return handler(event, AShareContext(event, context, self.create_order_event))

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
            timestamp=timestamp,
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

    def accept_intent_event(self, intent: OrderIntent, timestamp: Any) -> Event | None:
        if intent.timestamp != timestamp:
            raise ValueError("Order timestamp does not match the event")
        previous = self._intents.get(intent.order_id)
        if previous is not None:
            if previous != intent:
                raise ValueError(f"Conflicting order ID: {intent.order_id}")
            return None
        self._intents[intent.order_id] = intent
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
        journal = AShareJournal(
            account_id=self.account.account_id, initial_cash=self.account.init_cash,
            lot_size=self.account.lot_size, enforce_t1=self.account.enforce_t1,
        )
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
        engine.add_recorder(_JournalProjection(result))
        engine.subscribe("MARKET_BAR", self._begin_bar)
        engine.subscribe("MATCH_BAR", MarketCycleHandler(self))
        engine.subscribe("STRATEGY_BAR", StrategyBarHandler(self))
        engine.subscribe("STRATEGY_BAR", self._close_bar)
        engine.subscribe("CLOSE_BAR", SnapshotHandler(self))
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
        if self._history is not None:
            engine.add_source(IterableAshareProvider(self._history.events, source_id="history"))
        self.add_source(MarketBarProvider(self.bars))
        if self.external_events is not None:
            self.add_source(IterableAshareProvider(self.external_events))
        return engine

    def _begin_bar(self, event: Event, context: Any) -> Event:
        return context.create("MATCH_BAR", event.payload, source_id="market")

    def _close_bar(self, event: Event, context: Any) -> Event:
        return context.create("CLOSE_BAR", source_id="account")

    def run(self, *, start: Any | None = None, end: Any | None = None) -> BacktestResult:
        engine = self._ensure_engine()
        if self._history is not None and (start is not None or (
            end is not None and self._history.through is not None and pd.Timestamp(end) < self._history.through
        )):
            raise ValueError("A continuation must include its complete journal")
        engine.run(start=start, end=end)
        if self._result is None:
            raise RuntimeError("Backtest result was not initialized")
        self._result.journal.through = engine.now
        if self._history is not None and (engine.now is None or (
            self._history.through is not None and engine.now < self._history.through
        )):
            self._result.journal.through = self._history.through
        self._result.journal.order_number = self._order_number
        return self._result

    @classmethod
    def restore(
        cls,
        journal: AShareJournal,
        *,
        bars: Iterable[tuple[Any, pd.DataFrame]],
        strategy: Any | None,
        initial_cash: float,
        **kwargs: Any,
    ) -> AShareBacktest:
        if initial_cash != journal.initial_cash:
            raise ValueError("Initial cash does not match the journal")
        for key in ("account_id", "lot_size", "enforce_t1"):
            value = getattr(journal, key)
            if kwargs.setdefault(key, value) != value:
                raise ValueError(f"{key} does not match the journal")
        restored = cls(bars, strategy=strategy, initial_cash=initial_cash, **kwargs)
        restored._history = journal
        restored._order_number = journal.order_number
        for event in journal.events:
            if isinstance(event.payload, OrderFact):
                intent = event.payload.intent
                restored._intents[intent.order_id] = intent
        return restored

    @classmethod
    def replay(cls, journal: AShareJournal, *, initial_cash: float) -> BacktestResult:
        return cls.restore(journal, bars=(), strategy=None, initial_cash=initial_cash).run()


__all__ = ["AShareBacktest", "BacktestResult"]
