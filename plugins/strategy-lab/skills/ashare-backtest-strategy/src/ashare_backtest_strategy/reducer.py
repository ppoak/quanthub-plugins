"""A-share reducers: the only business writes into AShareState."""

from __future__ import annotations

from base_strategy import BaseEventReducer, Event
from base_strategy.handler import EventContextLike

from .action import ActionPlan, Entitlement
from .model import (
    AShareExecution,
    AShareOrder,
    CashDividend,
    CashFlow,
    OrderFact,
    OrderStatusFact,
    StockSplit,
    Valuation,
)


class OrderFactReducer(BaseEventReducer):
    def reduce(self, event: Event, context: EventContextLike) -> None:
        state = context.state
        fact: OrderFact = event.payload
        intent = fact.intent
        if not isinstance(fact, OrderFact):
            raise TypeError(f"Unexpected payload for {event.event_type}")
        if intent.timestamp != event.timestamp:
            raise ValueError(f"Invalid or duplicate order fact: {intent.order_id}")
        prior = state.orders.get(intent.order_id)
        if prior is not None:
            same = (
                prior.account_id == intent.account_id
                and prior.side == intent.side
                and prior.code == intent.code
                and prior.quantity == fact.quantity
                and prior.status == fact.status
            )
            if same:
                return
            raise ValueError(f"Conflicting order fact: {intent.order_id}")
        if event.event_type == "ORDER_ACCEPTED":
            if (fact.status != AShareOrder.ACCEPTED or intent.account_id != state.account_id
                    or not 0 < fact.quantity <= intent.quantity or not float(fact.quantity).is_integer()):
                raise ValueError(f"Invalid accepted order: {intent.order_id}")
        elif fact.status not in {AShareOrder.REJECTED, AShareOrder.MARGIN} or fact.quantity != 0:
            raise ValueError(f"Invalid rejected order: {intent.order_id}")
        if fact.status == AShareOrder.ACCEPTED:
            if intent.side == AShareOrder.BUY and (
                fact.quantity % state.lot_size != 0 or fact.quantity != int(intent.quantity) // state.lot_size * state.lot_size
            ):
                raise ValueError(f"Accepted buy order is not lot-aligned: {intent.order_id}")
            if intent.side == AShareOrder.SELL:
                available = state.available_quantity(intent.code, intent.timestamp)
                expected = int(intent.quantity) if int(intent.quantity) <= available else int(intent.quantity) // state.lot_size * state.lot_size
                if fact.quantity != expected or fact.quantity > available:
                    raise ValueError(f"Accepted sell order exceeds sellable holdings: {intent.order_id}")
        state.orders[intent.order_id] = AShareOrder(
            order_id=intent.order_id, account_id=intent.account_id, created_at=intent.timestamp,
            side=intent.side, code=intent.code, quantity=fact.quantity, execution_type=intent.execution_type,
            limit_price=intent.limit_price, trigger_price=intent.trigger_price, valid_until=intent.valid_until,
            status=fact.status, reason=fact.reason,
        )


class OrderStatusReducer(BaseEventReducer):
    def reduce(self, event: Event, context: EventContextLike) -> None:
        state = context.state
        fact: OrderStatusFact = event.payload
        if not isinstance(fact, OrderStatusFact):
            raise TypeError("Unexpected payload for ORDER_STATUS")
        order = state.orders.get(fact.order_id)
        if order is None:
            raise ValueError(f"Order status has no accepted order: {fact.order_id}")
        if fact.timestamp != event.timestamp or fact.timestamp < order.created_at:
            raise ValueError(f"Invalid order status time: {order.order_id}")
        if order.status in AShareOrder.TERMINAL:
            raise ValueError(f"Conflicting terminal order status: {order.order_id}")
        if fact.status in {AShareOrder.PARTIAL, AShareOrder.FILLED}:
            if not order.filled or (fact.status == AShareOrder.FILLED) != (order.remaining == 0):
                raise ValueError(f"Missing execution for status: {fact.status}")
        elif fact.status not in AShareOrder.TERMINAL | {AShareOrder.TRIGGERED, AShareOrder.UNQUALIFIED}:
            raise ValueError(f"Unsupported order status: {fact.status}")
        order.apply_status(fact.status, reason=fact.reason, triggered=fact.triggered)


class ExecutionReducer(BaseEventReducer):
    def reduce(self, event: Event, context: EventContextLike) -> None:
        state = context.state
        fact: AShareExecution = event.payload
        if not isinstance(fact, AShareExecution):
            raise TypeError("Unexpected payload for EXECUTION")
        order = state.orders.get(fact.order_id)
        if order is None:
            raise ValueError(f"Execution has no accepted order: {fact.order_id}")
        if fact.timestamp != event.timestamp or fact.execution_id != event.event_id:
            raise ValueError(f"Inconsistent execution identity: {fact.execution_id}")
        order.validate_execution(fact)
        state.apply_execution(fact)
        order.attach(fact)


class ValuationReducer(BaseEventReducer):
    def reduce(self, event: Event, context: EventContextLike) -> None:
        state = context.state
        valuation: Valuation = event.payload
        if not isinstance(valuation, Valuation):
            raise TypeError("Unexpected payload for VALUATION")
        if valuation.timestamp != event.timestamp:
            raise ValueError("Valuation timestamp does not match the event")
        for code, price in valuation.prices:
            position = state.positions.get(code)
            if position is not None and position.quantity:
                position.update_price(price)
        state.valued_at = event.timestamp


class SnapshotReducer(BaseEventReducer):
    def reduce(self, event: Event, context: EventContextLike) -> None:
        if event.payload != context.state.snapshot(event.timestamp):
            raise ValueError("Snapshot differs from the reduced state")


class CashFlowReducer(BaseEventReducer):
    def reduce(self, event: Event, context: EventContextLike) -> None:
        state = context.state
        flow: CashFlow = event.payload
        if not isinstance(flow, CashFlow):
            raise TypeError("Unexpected payload for CASH_FLOW")
        if flow.account_id != state.account_id:
            raise ValueError(f"Cash flow account does not match: {flow.account_id}")
        prior = state.cash_flows.get(flow.flow_id)
        if prior is not None:
            if prior != (event.timestamp, flow):
                raise ValueError(f"Conflicting cash flow: {flow.flow_id}")
            return
        state.apply_cash_flow(flow)
        state.cash_flows[flow.flow_id] = (event.timestamp, flow)


class ActionReducer(BaseEventReducer):
    def reduce(self, event: Event, context: EventContextLike) -> None:
        state = context.state
        kind = event.event_type
        immediate = kind in {"CASH_DIVIDEND", "STOCK_SPLIT"}
        if kind == "REGISTER_ACTION":
            plan = event.payload
            if not isinstance(plan, ActionPlan) or event.timestamp != plan.record_at:
                raise ValueError("Invalid corporate action registration")
            prior = state.registered_actions.get(plan.key)
            if prior is not None and prior != plan:
                raise ValueError(f"Conflicting corporate action registration: {plan.key}")
            state.registered_actions[plan.key] = plan
            return
        if immediate:
            action = event.payload
            if not isinstance(action, (CashDividend, StockSplit)):
                raise TypeError(f"Unexpected payload for {kind}")
            plan = ActionPlan(action, event.timestamp, event.timestamp, event.timestamp)
            registered = state.registered_actions.get(plan.key)
            if registered is not None and registered != plan:
                raise ValueError(f"Conflicting corporate action registration: {plan.key}")
            prior = state.corporate_actions.get(plan.key)
            if prior is not None:
                if prior.plan != plan:
                    raise ValueError(f"Conflicting corporate action: {plan.key}")
                return
            if plan.key in state.entitlements:
                raise ValueError(f"Action already registered: {plan.key}")
            fact = plan.confirm(state.position(action.code).quantity)
        else:
            fact = event.payload
            if not isinstance(fact, Entitlement):
                raise TypeError(f"Unexpected payload for {kind}")
            plan = fact.plan
            registered = state.registered_actions.get(plan.key)
            if registered is None or registered != plan:
                raise ValueError(f"Missing corporate action registration: {plan.key}")
            if kind == "ENTITLEMENT":
                if event.timestamp != plan.record_at or fact != plan.confirm(state.position(plan.action.code).quantity):
                    raise ValueError(f"Invalid record-date holding: {plan.key}")
                state.entitlements[plan.key] = fact
                state.corporate_actions_enabled = True
                return
            if state.entitlements.get(plan.key) != fact:
                raise ValueError(f"Missing record-date entitlement: {plan.key}")
        if immediate or kind == "EX_RIGHT":
            if event.timestamp != plan.ex_at:
                raise ValueError(f"Invalid ex time: {plan.key}")
            state.apply_ex_right(fact)
            if not immediate:
                return
        if event.timestamp != plan.settle_at:
            raise ValueError(f"Invalid settlement time: {plan.key}")
        state.settle(fact)
        state.corporate_actions_enabled = True


__all__ = ["ActionReducer", "CashFlowReducer", "ExecutionReducer", "OrderFactReducer", "OrderStatusReducer", "SnapshotReducer", "ValuationReducer"]
