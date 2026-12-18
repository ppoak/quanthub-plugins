"""A-share handlers and reducers for the shared base-strategy engine."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from base_strategy import BaseEventHandler, BaseEventReducer, Event

from .model import (
    AShareExecution,
    AShareOrder,
    CashDividend,
    CashFlow,
    MarketBar,
    OrderFact,
    OrderIntent,
    OrderStatusFact,
    StockSplit,
    Valuation,
)
from .view import StateView


@dataclass(frozen=True, slots=True)
class AShareContext:
    """Strategy and external-handler view over the shared event context."""

    event: Event
    _context: Any
    _order_factory: Any

    @property
    def now(self):
        return self.event.timestamp

    @property
    def state(self) -> StateView:
        return StateView(self._context.state, self.now)

    def emit(self, event: Event) -> Event:
        return self._context.emit(event)

    def create(self, event_type: str, payload: Any = None, **kwargs: Any) -> Event:
        return self._context.create(event_type, payload, **kwargs)

    def order(self, code: str, side: str, quantity: float, **kwargs: Any) -> Event:
        return self._order_factory(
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
        super().__init__("MATCH_BAR")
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
            view = AShareContext(event, context, self.backtest.create_order_event)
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
        super().__init__("CLOSE_BAR")
        self.backtest = backtest

    def handle(self, event: Event, context: Any) -> Event:
        queue = context.engine.queue
        if queue and queue[0][0] == event.timestamp:
            return context.create("CLOSE_BAR", source_id="account")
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

    def handle(self, event: Event, context: Any) -> Event | None:
        return self.backtest.accept_intent_event(event.payload, event.timestamp)


class OrderFactReducer(BaseEventReducer):
    def __init__(self, event_type: str) -> None:
        super().__init__(event_type)

    def reduce(self, event: Event, context: Any) -> None:
        fact: OrderFact = event.payload
        intent = fact.intent
        exchange = context.services["exchange"]
        if intent.timestamp != event.timestamp or intent.order_id in context.state.orders:
            raise ValueError(f"Invalid or duplicate order fact: {intent.order_id}")
        if (event.event_type == "ORDER_ACCEPTED") != (fact.status == AShareOrder.ACCEPTED):
            raise ValueError(f"Inconsistent acceptance status: {intent.order_id}")
        if fact.status == AShareOrder.ACCEPTED and (
            intent.account_id != context.state.account.account_id or not 0 < fact.quantity <= intent.quantity
            or not float(fact.quantity).is_integer()
        ):
            raise ValueError(f"Invalid accepted order: {intent.order_id}")
        order = exchange.apply_order_fact(fact)
        context.state.orders[order.order_id] = order


class OrderStatusReducer(BaseEventReducer):
    def __init__(self) -> None:
        super().__init__("ORDER_STATUS")

    def reduce(self, event: Event, context: Any) -> None:
        fact: OrderStatusFact = event.payload
        order = context.state.orders.get(fact.order_id)
        if order is None:
            raise ValueError(f"Order status has no accepted order: {fact.order_id}")
        if fact.timestamp != event.timestamp or fact.timestamp < order.created_at:
            raise ValueError(f"Invalid order status time: {order.order_id}")
        if order.status in AShareOrder.TERMINAL and order.status != fact.status:
            raise ValueError(f"Cannot change a terminal order: {order.order_id}")
        if fact.status not in AShareOrder.TERMINAL | {
            AShareOrder.TRIGGERED, AShareOrder.PARTIAL, AShareOrder.UNQUALIFIED,
        }:
            raise ValueError(f"Unsupported order status: {fact.status}")
        if fact.status in {AShareOrder.PARTIAL, AShareOrder.FILLED} and fact.status != order.status:
            raise ValueError(f"Missing execution for status: {fact.status}")
        context.services["exchange"].apply_order_status(order, fact)


class ExecutionReducer(BaseEventReducer):
    def __init__(self) -> None:
        super().__init__("EXECUTION")

    def reduce(self, event: Event, context: Any) -> None:
        fact: AShareExecution = event.payload
        order = context.state.orders.get(fact.order_id)
        if order is None:
            raise ValueError(f"Execution has no accepted order: {fact.order_id}")
        if fact.timestamp != event.timestamp or fact.execution_id != event.event_id:
            raise ValueError(f"Inconsistent execution identity: {fact.execution_id}")
        order.validate_execution(fact)
        context.state.account.apply_execution(fact)
        order.attach(fact)
        context.state.executions.append(fact)
        if order.status == AShareOrder.FILLED:
            context.services["exchange"].pending.remove(order)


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
        if event.payload != context.state.account.snapshot(event.timestamp):
            raise ValueError(f"Snapshot does not match account at {event.timestamp}")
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
        prior = context.state.cash_flows.get(flow.flow_id)
        if prior is not None:
            if prior != flow:
                raise ValueError(f"Conflicting cash flow: {flow.flow_id}")
            return
        context.state.account.apply_cash_flow(flow)
        context.state.cash_flows[flow.flow_id] = flow


__all__ = [
    "AShareContext",
    "CashDividendReducer",
    "CashFlowReducer",
    "ExecutionReducer",
    "MarketCycleHandler",
    "OrderFactReducer",
    "OrderIntentHandler",
    "OrderStatusReducer",
    "SnapshotHandler",
    "SnapshotReducer",
    "StockSplitReducer",
    "StrategyBarHandler",
    "ValuationReducer",
]