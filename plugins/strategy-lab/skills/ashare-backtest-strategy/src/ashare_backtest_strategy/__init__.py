"""Public API for the event-driven A-share backtest package."""

from .account import AShareAccount, AShareState
from .action import entitlement_event
from .backtest import AShareBacktest, BacktestResult
from .client import AShareClient
from .cost import FixedRateCommission, NoCommission, NoSlippage, VolumeShareSlippage
from .exchange import AShareExchange
from .handler import AShareContext
from .ledger import AShareLedger
from .model import (
    AShareExecution,
    AShareOrder,
    ASharePosition,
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
    IterableAshareProvider,
    MarketBarProvider,
    TimerProvider,
    cash_dividend_event,
    cash_flow_event,
    stock_split_event,
)

__all__ = [
    "AShareAccount",
    "AShareBacktest",
    "AShareClient",
    "AShareContext",
    "AShareExchange",
    "AShareExecution",
    "AShareLedger",
    "AShareOrder",
    "ASharePosition",
    "AShareState",
    "BacktestResult",
    "CashDividend",
    "CashFlow",
    "FixedRateCommission",
    "IterableAshareProvider",
    "MarketBar",
    "MarketBarProvider",
    "NoCommission",
    "NoSlippage",
    "OrderFact",
    "OrderIntent",
    "OrderStatusFact",
    "Snapshot",
    "StockSplit",
    "TimerProvider",
    "Valuation",
    "VolumeShareSlippage",
    "cash_dividend_event",
    "cash_flow_event",
    "entitlement_event",
    "stock_split_event",
]
