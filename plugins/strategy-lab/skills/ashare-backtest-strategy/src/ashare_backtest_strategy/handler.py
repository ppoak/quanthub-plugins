"""A-share handlers and reducers for the shared base-strategy engine."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from base_strategy import BaseEventHandler, BaseEventReducer, Event

from .account import AShareState
from .model import (
    AShareExecution,
    CashDividend,
    CashFlow,
    MarketBar,
    OrderFact,
    OrderIntent,
    OrderStatusFact,
    Snapshot,
    StockSplit,
    Valuation,
)


@dataclass(slots=True)
class AShareContext:
    """Strategy and external-handler view over the shared event context."""

    event: Event
    engine_context: Any
    backtest: Any

    @property
    def now(self):
        return self.event.timestamp

    @property
    def state(self) -> AShareState:
        return self.engine_context.state

    @property
    def engine(self):
        return self.engine_context.engine

    @property
    def services(self):
        return self.engine_context.services

    def emit(self, event: Event) -> Event:
        return self.engine.schedule(event)

    def create(self, event_type: str, payload: Any = None, **kwargs: Any) -> Event:
        return self.engine_context.create(event_type, payload, **kwargs)

    def order(self, code: str, side: str, quantity: float, **kwargs: Any) -> Event:
        return self.backtest.create_order_event(
            self.now,
            code,
            side,
            quantity,
            **kwargs,
        )

    create_order = order


class MarketCycleHandler(BaseEventHandler):
    """Match pending orders, mark the account, then invoke the strategy."""

    def __init__(self, backtest: Any) -> None:
        super().__init__("MARKET_BAR")
        self.backtest = backtest

    def handle(self, event: Event, context: Any) -> tuple[Event, ...]:
        payload: MarketBar = event.payload
        derived = list(
            self.backtest.exchange.match_bar(
                payload.bar,
                event.timestamp,
            )
        )
        valuation_codes = {
            code
            for code, position in self.backtest.account.positions.items()
            if position.quantity > 0
        }
        valuation_codes.update(
            item.payload.code
            for item in derived
            if item.event_type == "EXECUTION"
        )
        derived.append(
            Event(
                "VALUATION",
                event.timestamp,
                Valuation.from_frame(
                    event.timestamp,
                    payload.bar,
                    codes=valuation_codes,
                ),
                source_id="valuation",
                event_id=f"valuation:{event.timestamp}",
                record=True,
            )
        )
        derived.append(
            Event(
                "STRATEGY_BAR",
                event.timestamp,
                payload,
                source_id="strategy",
            )
        )
        return tuple(derived)


class StrategyBarHandler(BaseEventHandler):
    """Run strategy code only after matching and valuation events are settled."""

    def __init__(self, backtest: Any) -> None:
        super().__init__("STRATEGY_BAR")
        self.backtest = backtest

    def handle(self, event: Event, context: Any) -> tuple[Event, ...]:
        strategy = self.backtest.strategy
        result: Any = ()
        if strategy is not None:
            view = AShareContext(event, context, self.backtest)
            callback = getattr(strategy, "on_bar", strategy)
            result = callback(event.payload.bar, view)
        events: list[Event] = []
        if result is not None:
            items = (result,) if isinstance(result, (Event, OrderIntent)) else result
            for item in items:
                if isinstance(item, OrderIntent):
                    events.append(self.backtest.order_intent_event(item))
                elif isinstance(item, Event):
                    events.append(item)
                else:
                    raise TypeError(
                        "A-share strategies must return Event or OrderIntent values"
                    )
        return tuple(events)


class SnapshotHandler(BaseEventHandler):
    """Create the snapshot only after same-time facts have been reduced."""

    def __init__(self, backtest: Any) -> None:
        super().__init__("STRATEGY_BAR")
        self.backtest = backtest

    def handle(self, event: Event, context: Any) -> Event:
        return context.create(
            "SNAPSHOT",
            self.backtest.account.snapshot(event.timestamp),
            source_id="account",
            event_id=f"snapshot:{event.timestamp}",
            record=True,
        )


class OrderIntentHandler(BaseEventHandler):
    """Accept a strategy intent and emit a confirmed order fact."""

    def __init__(self, backtest: Any) -> None:
        super().__init__("ORDER_INTENT")
        self.backtest = backtest

    def handle(self, event: Event, context: Any) -> Event:
        return self.backtest.accept_intent_event(event.payload, event.timestamp)


class OrderFactReducer(BaseEventReducer):
    def __init__(self, event_type: str) -> None:
        super().__init__(event_type)

    def reduce(self, event: Event, context: Any) -> None:
        fact: OrderFact = event.payload
        order = context.services["exchange"].apply_order_fact(fact)
        context.state.orders[order.order_id] = order


class OrderStatusReducer(BaseEventReducer):
    def __init__(self) -> None:
        super().__init__("ORDER_STATUS")

    def reduce(self, event: Event, context: Any) -> None:
        fact: OrderStatusFact = event.payload
        order = context.state.orders.get(fact.order_id)
        if order is None:
            raise ValueError(f"Order status has no accepted order: {fact.order_id}")
        order.apply_status(fact.status, reason=fact.reason, triggered=fact.triggered)
        context.services["exchange"].apply_order_status(order, fact)


class ExecutionReducer(BaseEventReducer):
    def __init__(self) -> None:
        super().__init__("EXECUTION")

    def reduce(self, event: Event, context: Any) -> None:
        fact: AShareExecution = event.payload
        order = context.state.orders.get(fact.order_id)
        if order is None:
            raise ValueError(f"Execution has no accepted order: {fact.order_id}")
        if fact.execution_id not in order.executions:
            order.attach(fact)
            context.state.account.apply_execution(fact)
            context.state.executions.append(fact)


class ValuationReducer(BaseEventReducer):
    def __init__(self) -> None:
        super().__init__("VALUATION")

    def reduce(self, event: Event, context: Any) -> None:
        valuation: Valuation = event.payload
        context.state.account.update_prices(valuation.as_mapping())
        if not context.state.valuations or context.state.valuations[-1] != valuation.timestamp:
            context.state.valuations.append(valuation.timestamp)


class SnapshotReducer(BaseEventReducer):
    def __init__(self) -> None:
        super().__init__("SNAPSHOT")

    def reduce(self, event: Event, context: Any) -> None:
        if not context.state.snapshots or context.state.snapshots[-1] != event.payload:
            context.state.snapshots.append(event.payload)


class CashDividendReducer(BaseEventReducer):
    def __init__(self) -> None:
        super().__init__("CASH_DIVIDEND")

    def reduce(self, event: Event, context: Any) -> None:
        action: CashDividend = event.payload
        if any(
            (action.action_id and existing.action_id == action.action_id)
            or (not action.action_id and existing == action)
            for existing in context.state.corporate_actions
        ):
            return
        context.state.account.apply_dividend(action)
        context.state.corporate_actions.append(action)


class StockSplitReducer(BaseEventReducer):
    def __init__(self) -> None:
        super().__init__("STOCK_SPLIT")

    def reduce(self, event: Event, context: Any) -> None:
        action: StockSplit = event.payload
        if any(
            (action.action_id and existing.action_id == action.action_id)
            or (not action.action_id and existing == action)
            for existing in context.state.corporate_actions
        ):
            return
        context.state.account.apply_split(action)
        context.state.corporate_actions.append(action)


class CashFlowReducer(BaseEventReducer):
    def __init__(self) -> None:
        super().__init__("CASH_FLOW")

    def reduce(self, event: Event, context: Any) -> None:
        flow: CashFlow = event.payload
        if flow.account_id != context.state.account.account_id:
            raise ValueError(f"Cash flow account does not match: {flow.account_id}")
        if any(existing.flow_id == flow.flow_id for existing in context.state.cash_flows):
            return
        context.state.account.cash += flow.amount
        context.state.cash_flows.append(flow)


__all__ = [
    "AShareContext",
    "CashDividendReducer",
    "CashFlowReducer",
    "ExecutionReducer",
    "MarketCycleHandler",
    "OrderFactReducer",
    "OrderIntentHandler",
    "OrderStatusReducer",
    "SnapshotReducer",
    "SnapshotHandler",
    "StockSplitReducer",
    "StrategyBarHandler",
    "ValuationReducer",
]