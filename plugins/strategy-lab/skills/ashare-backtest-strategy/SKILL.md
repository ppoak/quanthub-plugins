---
name: ashare-backtest-strategy
description: Build and validate deterministic local A-share backtests using next-bar matching, T+1, board lots, commission, slippage, and ledger-based evaluation.
---

# A-share Backtest Strategy

复用项目已有的 Python 3.12+ 环境，按下文安装缺少的依赖。`<path-to-skill>` 为本 Skill 的安装目录。

## 安装

先检查项目已有的 Python 包。缺少或需更新时，从 [Releases](https://github.com/ppoak/quanthub-plugins/releases) 选择 `ashare-backtest-strategy@版本号`，并按其说明选择兼容的 `base-strategy` 版本，在已有 uv 项目目录一起安装：

```sh
uv add "base-strategy @ https://github.com/ppoak/quanthub-plugins/releases/download/base-strategy@<base-strategy-version>/base_strategy-<base-strategy-version>-py3-none-any.whl" "ashare-backtest-strategy @ https://github.com/ppoak/quanthub-plugins/releases/download/ashare-backtest-strategy@<ashare-backtest-strategy-version>/ashare_backtest_strategy-<ashare-backtest-strategy-version>-py3-none-any.whl"
```

将命令中的版本占位符替换为实际发布版本，不带 `v`；文件名以 Release 附件为准。两个包的版本分别选择，无需相同。仅使用 Python 包无需安装插件。保留项目的 `pyproject.toml` 和 `uv.lock`，其他环境运行 `uv sync --locked`。复用已有环境和配置。

导出使用 `AShareLedger.export()` 写出 CSV，不依赖旧的 Excel Store。通用事件运行时安装说明见 [Base Strategy 安装说明](../base-strategy/SKILL.md#安装)。

本 skill 提供本地 A 股历史回测后端，负责订单提交、下一 bar 撮合、T+1 与整手约束、费用和滑点、持仓估值、账本事实记录及回测评估。行情、策略、定时器和外部事件统一进入 `base-strategy` 的单事件队列；处理器生成后续事件，只有已确认事实归约账户状态。使用 `AShareBacktest` 运行策略，由 `AShareLedger` 查询订单、成交、快照和公司行动。

```python
from ashare_backtest_strategy import AShareBacktest, AShareOrder, FixedRateCommission

start = bars[0][0]

class Strategy:
    def on_bar(self, bar, context):
        if context.now == start:
            return [context.order("000001.SZ", AShareOrder.BUY, 100)]
        return ()

result = AShareBacktest(
    bars,
    strategy=Strategy(),
    initial_cash=1_000_000,
    commission=FixedRateCommission(rate=0.0003, min_commission=5.0, stamp_duty=0.001),
).run()
executions = result.ledger.executions
```

日线 bar 的事件顺序为：先用当前 bar 撮合此前排队的订单，再由确认的成交和估值事件更新状态，之后才调用策略提交本轮信号。新订单在下一根 bar 撮合；数量默认向下取整到 100 股，并执行 T+1 可卖约束。策略可返回 `OrderIntent` 或事件，结果从 `AShareLedger` 和 `BacktestResult.evaluate()` 读取。

先在短区间核对订单与成交的关联键、费用、账户净值和账本回放。完整生命周期及 A 股规则见 [回测参考](references/backtest.md)。

## 编写策略循环

将每个交易日的全市场行情整理成以证券代码为索引、包含 OHLCV 列的 DataFrame，并以 `(timestamp, bar)` 迭代器传给 `AShareBacktest`。策略只使用当前及更早数据计算信号；`context.order()` 创建意图事件，不能直接修改账户、订单或账本。定时器可通过 `TimerProvider` 注册，外部事件可通过 `IterableAshareProvider` 注册；它们与行情共用同一引擎。

[策略运行路径](references/backtest.md) 说明统一事件队列、成交时点、回放和导出。临时回归脚本放在工作树 `.tmp/ashare_check/`，不进入发布物；`examples/` 不承担测试入口。

```sh
uv run --locked python "<path-to-skill>/examples/example_strategy_loop.py"
```
