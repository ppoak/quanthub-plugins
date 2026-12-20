"""Run a small A-share strategy through the base event engine."""

from __future__ import annotations

import pandas as pd
from base_strategy import EventEngine
from ashare_backtest_strategy import AShareOrder, AShareState, FixedRateCommission, register_ashare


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
        for date, close in zip(dates, closes, strict=True)
    ]

    class Strategy:
        def on_bar(self, bar, context):
            if context.now == dates[0]:
                return context.order("000001.SZ", AShareOrder.BUY, 100)

    engine = EventEngine(state=AShareState(account_id="backtest", initial_cash=1_000_000))
    recorder = register_ashare(
        engine,
        bars=bars,
        strategy=Strategy(),
        commission=FixedRateCommission(rate=0.0003, min_commission=5.0, stamp_duty=0.001),
    )
    engine.run()
    return {
        "orders": len(recorder.orders),
        "executions": len(recorder.executions),
        "final_cash": engine.state.cash,
        "final_nav": engine.state.net_asset_value,
    }


if __name__ == "__main__":
    print(run_example())
