"""Register the A-share domain on the generic base-strategy engine."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from base_strategy import EventEngine

from .constraint import AShareConstraints
from .cost import NoCommission, NoSlippage
from .handler import (
    ActionRegistrationHandler,
    CallbackHandler,
    CancelHandler,
    EntitlementHandler,
    MarketBarHandler,
    MatchBarHandler,
    OrderFactory,
    OrderIntentHandler,
    SnapshotFinalizer,
    StrategyBarHandler,
)
from .provider import AShareInput, MarketBarProvider
from .recorder import AShareRecorder
from .reducer import (
    ActionReducer,
    CashFlowReducer,
    ExecutionReducer,
    OrderFactReducer,
    OrderStatusReducer,
    SnapshotReducer,
    ValuationReducer,
)
from .state import AShareState


def _register_reducers(engine: EventEngine) -> None:
    for event_type in ("ORDER_ACCEPTED", "ORDER_REJECTED"):
        engine.add_reducer(event_type, OrderFactReducer(event_type))
    for event_type, reducer in (
        ("ORDER_STATUS", OrderStatusReducer("ORDER_STATUS")),
        ("EXECUTION", ExecutionReducer("EXECUTION")),
        ("VALUATION", ValuationReducer("VALUATION")),
        ("SNAPSHOT", SnapshotReducer("SNAPSHOT")),
        ("CASH_FLOW", CashFlowReducer("CASH_FLOW")),
    ):
        engine.add_reducer(event_type, reducer)
    for event_type in (
        "REGISTER_ACTION", "CASH_DIVIDEND", "STOCK_SPLIT", "ENTITLEMENT", "EX_RIGHT", "ACTION_SETTLED",
    ):
        engine.add_reducer(event_type, ActionReducer(event_type))


def register_ashare(
    engine: EventEngine,
    *,
    bars: Iterable[tuple[Any, Any]],
    strategy: Any | None = None,
    external_events: Iterable[Any] | Any | None = (),
    corporate_actions: Iterable[Any] | Any | None = None,
    extra_sources: Iterable[Any] = (),
    commission: Any | None = None,
    slippage: Any | None = None,
) -> AShareRecorder:
    """Register A-share rules and projections on one base event engine.

    The caller owns ``EventEngine`` and ``AShareState`` and decides when to run
    or replay the engine. This function only installs A-share services,
    handlers, reducers, recorders, and event sources.
    """
    if not isinstance(engine, EventEngine):
        raise TypeError("engine must be an EventEngine")
    if not isinstance(engine.state, AShareState):
        raise TypeError("engine.state must be an AShareState")

    rules = AShareConstraints(
        state=engine.state,
        commission=commission or NoCommission(),
        slippage=slippage or NoSlippage(),
    )
    order_factory = OrderFactory.from_state(engine.state)
    recorder = AShareRecorder(engine.state)
    engine.services.update(
        rules=rules,
        commission=rules.commission,
        slippage=rules.slippage,
        order_factory=order_factory,
    )

    engine.subscribe("MARKET_BAR", MarketBarHandler())
    engine.subscribe("MATCH_BAR", MatchBarHandler())
    engine.subscribe("STRATEGY_BAR", StrategyBarHandler(strategy))
    engine.subscribe("ORDER_INTENT", OrderIntentHandler())
    engine.subscribe("CANCEL_INTENT", CancelHandler())
    engine.subscribe("ENTITLEMENT", EntitlementHandler())
    registration = ActionRegistrationHandler()
    engine.subscribe("REGISTER_ACTION", registration)
    engine.add_recorder(recorder)
    engine.add_recorder(registration)
    engine.add_finalizer(registration.finalize)
    engine.add_finalizer(SnapshotFinalizer())
    _register_reducers(engine)

    engine.add_source(MarketBarProvider(bars))
    if external_events is not None:
        engine.add_source(AShareInput(external_events))
    if corporate_actions is not None:
        engine.add_source(AShareInput(corporate_actions, source_id="corporate_action"))
    for source in extra_sources:
        engine.add_source(AShareInput(source))
    return recorder


def subscribe_ashare(engine: EventEngine, event_type: str, callback: Any) -> Any:
    """Subscribe a callback with the A-share read-only context."""
    if not isinstance(engine, EventEngine):
        raise TypeError("engine must be an EventEngine")
    return engine.subscribe(event_type, CallbackHandler(event_type, callback))


__all__ = ["register_ashare", "subscribe_ashare"]
