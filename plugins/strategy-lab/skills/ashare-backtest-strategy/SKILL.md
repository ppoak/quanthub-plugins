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

本版需要 [Base Strategy](../base-strategy/SKILL.md#安装) `>=0.2.0` 和 `pandas>=2.2.0`。只运行本地模拟，不接入交易账户。

## 运行策略

运行[完整示例](examples/example_strategy_loop.py)，查看订单数、模拟成交数、期末现金和净值：

```sh
uv run --locked python "<path-to-skill>/examples/example_strategy_loop.py"
```

接入自己的行情时，按交易时间递增提供 `(timestamp, bar)`。每个 `bar` 是以证券代码为唯一索引的 DataFrame，包含 `open`、`high`、`low`、`close` 和 `volume`。下面用首个交易日产生一次信号，`bars` 可为生成器。费率仅为示例参数。

```python
from ashare_backtest_strategy import AShareBacktest, AShareOrder, FixedRateCommission

class Strategy:
    submitted = False

    def on_bar(self, bar, context):
        if not self.submitted:
            self.submitted = True
            return context.order("000001.SZ", AShareOrder.BUY, 100)

result = AShareBacktest(
    bars,
    strategy=Strategy(),
    initial_cash=1_000_000,
    commission=FixedRateCommission(rate=0.0003, min_commission=5.0, stamp_duty=0.001),
).run()
executions = result.ledger.executions
metrics = result.evaluate()
```

先撮合此前的挂单，再按当前收盘价估值，最后调用策略。策略只使用此时可见的数据，通过 `context.state.account` 读取账户。返回的 `context.order()` 是下单意图，市价单最早在下一根可交易 bar 的开盘价基础上撮合。实际成交以 `result.ledger.executions` 为准。

## 核对结果

- 先跑短区间，用 `order_id` 对照订单与成交，按成交额和费用复算现金，核对每日持仓市值、应收股息和净值。`result.ledger.export("output")` 导出五张 CSV 表。
- 用 `AShareBacktest.replay(result.journal, initial_cash=1_000_000)` 重建账户。需要接着运行时，使用 `restore()` 并提供后续行情和策略。
- 使用未复权价格研究分红、送股或转增时，通过 `corporate_actions` 提供登记、除权除息和到账或上市时点。具体的[交易约束、事件输入、公司行动和续跑方法](references/backtest.md)见回测参考。
