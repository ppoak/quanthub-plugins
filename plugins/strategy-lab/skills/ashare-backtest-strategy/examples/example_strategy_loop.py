"""Run a small strategy through the event-driven A-share backend."""

from __future__ import annotations

import pandas as pd
from ashare_backtest_strategy import AShareBacktest, AShareOrder, FixedRateCommission


def run_example() -> dict[str, float | int]:
    closes = [10.0, 10.4, 11.0, 9.8]
    dates = pd.bdate_range("2026-01-05", periods=len(closes))
    bars = [
        (
            date,
            pd.DataFrame(
                {
                    "open": [close],
                    "high": [close * 1.01],
                    "low": [close * 0.99],
                    "close": [close],
                    "volume": [10_000_000.0],
                },
                index=pd.Index(["000001.SZ"], dtype="string", name="code"),
            ),
        )
        for date, close in zip(dates, closes)
    ]

    class Strategy:
        def on_bar(self, bar, context):
            if context.now == dates[0]:
                return context.order("000001.SZ", AShareOrder.BUY, 100)

    result = AShareBacktest(
        bars,
        strategy=Strategy(),
        initial_cash=1_000_000,
        commission=FixedRateCommission(rate=0.0003, min_commission=5.0, stamp_duty=0.001),
    ).run()
    return {
        "orders": len(result.ledger.orders),
        "executions": len(result.ledger.executions),
        "final_cash": result.final_cash,
        "final_nav": result.final_nav,
    }


if __name__ == "__main__":
    print(run_example())
