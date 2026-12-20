"""A-share domain specialization for the base-strategy event runtime."""

from .action import ActionPlan, Entitlement, action_event, entitlement_event
from .constraint import AShareConstraints
from .cost import FixedRateCommission, NoCommission, NoSlippage, VolumeShareSlippage
from .handler import AShareContext, SnapshotFinalizer
from .model import (
    AShareExecution,
    AShareOrder,
    ASharePosition,
    AShareStateSnapshot,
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
from .provider import (
    AShareInput,
    MarketBarProvider,
    cash_dividend_event,
    cash_flow_event,
    stock_split_event,
    validate_input,
)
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
from .runtime import register_ashare, subscribe_ashare
from .state import AShareState
from .view import OrderView, PositionView, StateView

__all__ = [
    "AShareConstraints",
    "AShareContext",
    "AShareExecution",
    "AShareInput",
    "AShareOrder",
    "ASharePosition",
    "AShareRecorder",
    "AShareState",
    "ActionPlan",
    "ActionReducer",
    "CashDividend",
    "CashFlow",
    "CashFlowReducer",
    "Entitlement",
    "ExecutionReducer",
    "FixedRateCommission",
    "MarketBar",
    "MarketBarProvider",
    "NoCommission",
    "NoSlippage",
    "OrderFact",
    "OrderFactReducer",
    "OrderIntent",
    "OrderStatusFact",
    "OrderStatusReducer",
    "OrderView",
    "PositionView",
    "Snapshot",
    "SnapshotFinalizer",
    "SnapshotReducer",
    "StateView",
    "StockSplit",
    "Valuation",
    "ValuationReducer",
    "VolumeShareSlippage",
    "action_event",
    "cash_dividend_event",
    "cash_flow_event",
    "entitlement_event",
    "register_ashare",
    "stock_split_event",
    "subscribe_ashare",
    "validate_input",
]
