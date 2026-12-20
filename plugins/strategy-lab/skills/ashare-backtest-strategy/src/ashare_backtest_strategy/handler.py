"""A-share handlers and strategy-facing read-only context."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from base_strategy import BaseEventHandler, Event, Recorder

from .action import ActionPlan, Entitlement, action_event
from .model import AShareOrder, MarketBar, OrderIntent, Valuation
from .provider import validate_input
from .view import StateView


@dataclass(slots=True)
class OrderFactory:
    number: int = 0

    @classmethod
    def from_state(cls, state: Any) -> OrderFactory:
        numbers = []
        for order_id in state.orders:
            prefix, _, suffix = str(order_id).partition(":")
            if prefix == "order" and suffix.isdigit():
                numbers.append(int(suffix))
        return cls(max(numbers, default=0))

    def event(self, timestamp: Any, account_id: str, code: str, side: str, quantity: float, **kwargs: Any) -> Event:
        self.number += 1
        allowed = {"execution_type", "limit_price", "trigger_price", "valid_until"}
        unexpected = set(kwargs) - allowed
        if unexpected:
            names = ", ".join(sorted(unexpected))
            raise TypeError(f"Unexpected order arguments: {names}")
        intent = OrderIntent(
            order_id=f"order:{self.number}",
            account_id=account_id,
            timestamp=timestamp,
            side=side,
            code=code,
            quantity=quantity,
            execution_type=kwargs.get("execution_type", AShareOrder.MARKET),
            limit_price=kwargs.get("limit_price"),
            trigger_price=kwargs.get("trigger_price"),
            valid_until=kwargs.get("valid_until"),
        )
        return Event(
            "ORDER_INTENT", timestamp, intent, source_id="strategy",
            event_id=f"intent:{intent.order_id}",
        )


@dataclass(frozen=True, slots=True)
class AShareContext:
    event: Event
    state: StateView
    _create: Callable[..., Event]
    _orders: OrderFactory
    _emit: Callable[[Event], Event]

    @property
    def now(self):
        return self.event.timestamp

    def create(self, event_type: str, payload: Any = None, **kwargs: Any) -> Event:
        return self._create(event_type, payload, timestamp=kwargs.pop("timestamp", self.now), **kwargs)

    def emit(self, event: Event) -> Event:
        validate_input(event, strategy=True)
        return self._emit(event)

    def order(self, code: str, side: str, quantity: float, **kwargs: Any) -> Event:
        return self._orders.event(self.now, self.state.account_id, code, side, quantity, **kwargs)

    def cancel(self, order_id: str) -> Event:
        return self.create("CANCEL_INTENT", order_id, source_id="strategy")


class MarketBarHandler(BaseEventHandler):
    def __init__(self) -> None:
        super().__init__("MARKET_BAR")

    def handle(self, event: Event, context: Any) -> Event:
        return context.create("MATCH_BAR", event.payload, source_id="market")


class MatchBarHandler(BaseEventHandler):
    def __init__(self) -> None:
        super().__init__("MATCH_BAR")

    def handle(self, event: Event, context: Any) -> tuple[Event, ...]:
        payload: MarketBar = event.payload
        derived = context.services["rules"].match(payload.bar, event.timestamp)
        codes = {code for code, position in context.state.positions.items() if position.quantity > 0}
        codes.update(item.payload.code for item in derived if item.event_type == "EXECUTION")
        codes.update(
            order.code for order in context.state.orders.values()
            if order.status in AShareOrder.ACTIVE and order.remaining > 0
        )
        valuation = context.create(
            "VALUATION",
            Valuation.from_frame(event.timestamp, payload.bar, codes=codes),
            source_id="valuation",
            event_id=f"valuation:{event.timestamp}",
            record=True,
        )
        return (
            *derived,
            valuation,
            context.create("STRATEGY_BAR", payload, source_id="strategy"),
        )


def _returned_events(result: Any) -> Iterator[Event]:
    if result is None:
        return
    values: Iterable[Any] = (result,) if isinstance(result, Event) else result
    for item in values:
        if not isinstance(item, Event):
            raise TypeError(f"Callbacks may return only Event values, got {type(item).__name__}")
        yield item


class StrategyBarHandler(BaseEventHandler):
    def __init__(self, strategy: Any | None) -> None:
        super().__init__("STRATEGY_BAR")
        self.strategy = strategy

    def handle(self, event: Event, context: Any) -> Iterator[Event]:
        if self.strategy is None:
            return
        callback = getattr(self.strategy, "on_bar", self.strategy)
        view = AShareContext(
            event,
            StateView(context.state, event.timestamp),
            context.create,
            context.services["order_factory"],
            context.emit,
        )
        for item in _returned_events(callback(event.payload.bar, view)):
            validate_input(item, strategy=True)
            yield item


class CallbackHandler(BaseEventHandler):
    def __init__(self, event_type: str, callback: Callable[..., Any]) -> None:
        super().__init__(event_type)
        self.callback = callback

    def handle(self, event: Event, context: Any) -> Iterator[Event]:
        view = AShareContext(
            event,
            StateView(context.state, event.timestamp),
            context.create,
            context.services["order_factory"],
            context.emit,
        )
        for item in _returned_events(self.callback(event, view)):
            validate_input(item, strategy=True)
            yield item


class OrderIntentHandler(BaseEventHandler):
    def __init__(self) -> None:
        super().__init__("ORDER_INTENT")
        self.intents: dict[str, OrderIntent] = {}

    def handle(self, event: Event, context: Any) -> Event | None:
        intent: OrderIntent = event.payload
        if not isinstance(intent, OrderIntent):
            raise TypeError("Unexpected payload for ORDER_INTENT")
        if intent.timestamp != event.timestamp:
            raise ValueError("Order timestamp does not match the event")
        if intent.order_id in context.state.orders:
            raise ValueError(f"Conflicting order ID: {intent.order_id}")
        prior = self.intents.get(intent.order_id)
        if prior is not None:
            if prior != intent:
                raise ValueError(f"Conflicting order ID: {intent.order_id}")
            return None
        self.intents[intent.order_id] = intent
        fact = context.services["rules"].accept(intent)
        status = "ORDER_ACCEPTED" if fact.status == AShareOrder.ACCEPTED else "ORDER_REJECTED"
        return context.create(
            status,
            fact,
            source_id="constraints",
            event_id=f"order:{intent.order_id}",
            record=True,
        )


class CancelHandler(BaseEventHandler):
    def __init__(self) -> None:
        super().__init__("CANCEL_INTENT")

    def handle(self, event: Event, context: Any) -> Event | None:
        if not isinstance(event.payload, str):
            raise TypeError("Unexpected payload for CANCEL_INTENT")
        order = context.state.orders.get(event.payload)
        if order is None:
            raise ValueError(f"Unknown order for cancellation: {event.payload}")
        if order.status in AShareOrder.TERMINAL:
            return None
        return context.services["rules"].status_event(order, event.timestamp, AShareOrder.CANCELED)


class ActionRegistrationHandler(BaseEventHandler, Recorder):
    """Collect record-date plans; the finalizer confirms them after all facts."""

    def __init__(self) -> None:
        super().__init__("REGISTER_ACTION")
        self.plans: dict[str, ActionPlan] = {}

    def on_event(self, event: Event, context: Any) -> None:
        return None

    def on_recorded(self, event: Event, context: Any) -> None:
        if event.event_type == "REGISTER_ACTION":
            plan = event.payload
            prior = self.plans.get(plan.key)
            if prior is not None and prior != plan:
                raise ValueError(f"Conflicting corporate action: {plan.key}")
            self.plans[plan.key] = plan
        elif event.event_type == "ENTITLEMENT":
            self.plans.pop(event.payload.plan.key, None)

    def handle(self, event: Event, context: Any) -> None:
        plan: ActionPlan = event.payload
        if not isinstance(plan, ActionPlan):
            raise TypeError("Unexpected payload for REGISTER_ACTION")
        if event.timestamp != plan.record_at:
            raise ValueError("Action timestamp must match the record close")
        if plan.key in context.state.entitlements or plan.key in context.state.corporate_actions:
            raise ValueError(f"Action already registered: {plan.key}")
        prior = self.plans.get(plan.key)
        if prior is not None and prior != plan:
            raise ValueError(f"Conflicting corporate action: {plan.key}")
        self.plans[plan.key] = plan

    def finalize(self, timestamp: Any, engine: Any) -> Iterator[Event]:
        state = engine.state
        due = [plan for plan in self.plans.values() if plan.record_at == timestamp]
        for plan in due:
            yield action_event("ENTITLEMENT", timestamp, plan.confirm(state.position(plan.action.code).quantity))
            self.plans.pop(plan.key, None)


class SnapshotFinalizer:
    """Create one end-of-timestamp snapshot after all derived facts settle."""

    def __call__(self, timestamp: Any, engine: Any) -> Event | None:
        state = engine.state
        if state.valued_at != timestamp:
            return None
        return Event(
            "SNAPSHOT", timestamp, state.snapshot(timestamp), source_id="valuation",
            event_id=f"snapshot:{timestamp}", record=True,
        )


class EntitlementHandler(BaseEventHandler):
    def __init__(self) -> None:
        super().__init__("ENTITLEMENT")

    def handle(self, event: Event, context: Any) -> tuple[Event, Event]:
        fact: Entitlement = event.payload
        if not isinstance(fact, Entitlement):
            raise TypeError("Unexpected payload for ENTITLEMENT")
        if event.timestamp != fact.plan.record_at:
            raise ValueError("Entitlement timestamp must match record_at")
        return (
            action_event("EX_RIGHT", fact.plan.ex_at, fact, sequence=10),
            action_event("ACTION_SETTLED", fact.plan.settle_at, fact, sequence=10),
        )


__all__ = [
    "AShareContext",
    "ActionRegistrationHandler",
    "CallbackHandler",
    "CancelHandler",
    "EntitlementHandler",
    "MarketBarHandler",
    "MatchBarHandler",
    "OrderFactory",
    "OrderIntentHandler",
    "SnapshotFinalizer",
    "StrategyBarHandler",
]
