---
name: ashare-backtest-strategy
description: Build and validate deterministic local A-share backtests using next-bar matching, T+1, board lots, commission, slippage, and reducer-based state.
---

# A 股事件运行模型

`ashare-backtest-strategy` 只提供 A 股领域规则，并直接注册到 `base_strategy.EventEngine`。它不再提供 `AShareBacktest`、`AShareAccount`、`AShareClient`、`AShareExchange` 或 `AShareLedger` 兼容入口。

`ashare-backtest-strategy` 0.2.0 依赖 `base-strategy>=0.2.0`。[策略示例](examples/example_strategy_loop.py) 使用两个包的 0.2.0 版本。

## 运行方式

调用方创建通用引擎和 A 股状态，再注册领域组件：

```python
from base_strategy import EventEngine
from ashare_backtest_strategy import AShareState, register_ashare

engine = EventEngine(state=AShareState(initial_cash=1_000_000))
recorder = register_ashare(
    engine,
    bars=bars,
    strategy=strategy,
    external_events=external_events,
)
engine.run()
```

`register_ashare()` 只装配 Provider、A 股 Handler、Reducer、规则服务和 Recorder；运行、回放、Journal 及 StateStore 仍由 `base_strategy` 负责。`engine.state` 必须是 `AShareState`。订单、成交、估值、公司行动和资金流的业务状态只能由 A 股 Reducer 写入，Provider、Handler 和 Recorder 不直接改写业务状态。执行记录从 `recorder.executions` 读取，不从 `engine.state` 读取。

## A 股领域职责

- `MarketBarProvider` 将按时间递增的 `(timestamp, DataFrame)` 转成行情事件。
- 通用 `base_strategy.IterableEventSource` 提供可选的策略定时事件。
- `AShareConstraints` 计算下一根 bar 的撮合事实，执行 100 股整手、零股卖出、T+1、停牌、有效期、价格触发、成交量、现金、手续费和滑点规则。
- A 股 Handler 负责从行情和策略意图生成后续事件，并检查策略/外部输入不能伪造内部确认事件。
- A 股 Reducer 是 `AShareState` 的唯一业务写入口。订单、成交、估值、现金流和公司行动均通过 `record=True` 的确认事件写入状态。
- `AShareRecorder` 只观察事件并生成订单、成交、快照、公司行动和现金流投影，不修改状态。公司行动登记 Handler 由引擎作为 Recorder 调用，只维护待登记计划，不写入交易状态。

## 事件时序

行情事件使用 sequence `0`。同一行情时间内，依次处理已有订单撮合、成交/订单状态、估值、策略事件及其新订单；新订单不会在提交当根 bar 成交。时间戳结束时，注册的权益事件先生成确认事件，最后生成快照。

策略只能读取 `AShareContext.state` 的只读视图，并返回 `Event`、事件迭代对象或 `None`。订单意图不是成交事实；成交必须由撮合 Handler 产生并由 Reducer 写入状态。

## 验证边界

使用工作树 `.tmp/` 中的临时测试验证 Provider、sequence、T+1、整手、停牌、成交量、Reducer/Journal/Recorder 交互。临时测试和运行产物不进入发布包。发布前从干净隔离目录构建 wheel，核对包内没有旧的 Account、Client、Exchange、Ledger 或 `backtest.py` 模块。
