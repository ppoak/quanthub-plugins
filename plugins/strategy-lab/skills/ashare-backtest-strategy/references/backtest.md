# A 股回测流程

调用方创建 `base_strategy.EventEngine`，再用 `register_ashare()` 注册行情、策略、定时器和外部事件。所有事件按 `(timestamp, sequence)` 派发。策略返回意图，撮合器产生确认事实，A 股 Reducer 更新 `AShareState`。`engine.state` 是当前领域状态，`engine.journal` 保存事实，`AShareRecorder` 提供查询和导出。入门见[运行策略](../SKILL.md#运行方式)。

## 交易时点和约束

1. 每个时间戳只提供一张全市场行情表。先按挂单顺序撮合前单，同一证券共享本根 bar 的成交量，只有实际成交消耗额度。先成交的卖单净回款可供排在后面的买单使用，不能预支后序卖单的款项。
2. 用当前有效收盘价估值。缺少有效收盘价时保留持仓最近的有效标记，不把缺失值当零。策略随后读取 `context.state` 的只读视图，返回 `Event`、它们的可迭代对象或 `None`。同刻衍生事件结算后生成快照。
3. 新单最早在下一根 bar 撮合。默认每手 100 股，向下取整；卖出可把已有零股一次卖完。T+1 按交易日期限制当日买入量，`context.state.available_quantity(code)` 还会扣除尚未上市的送转股。

- 提供 `suspended` 和 `st` 标志时，任一为真均不触发或成交。`UNQUALIFIED` 保留挂单，恢复可交易后继续撮合。每根 bar 先检查 `timestamp > valid_until`，超期记为 `EXPIRED`。部分成交的剩余数量沿用同一有效期。
- 市价单基准为开盘价，缺有效开盘价不成交。`volume` 以股计，非正或无效值不成交；省略整列表示不限制成交量，仅适用于简化模拟。
- `STOP`、`TARGET` 在开盘已触发时使用开盘价，否则用盘中触发价。`STOPLIMIT` 在盘中首次触发时，如果无法确认触发后满足限价，只记触发，等待后续 bar；`TARGETLIMIT` 从触发后的下一根 bar 起检查限价。滑点后仍受限价约束。
- 省略费用和滑点策略时按零费用、零滑点模拟。`FixedRateCommission` 每笔取按费率计算的佣金与最低佣金中的较大值，卖出另计显式传入的 `stamp_duty`。`order.executed_price` 为成交额除以成交股数，费用单列。`VolumeShareSlippage()` 根据订单参与量向 bar 的高价或低价移动。

## 定时器和资金流

在 `engine.run()` 前调用 `engine.add_source(IterableEventSource(events, source_id="timer"))`，用 `subscribe_ashare(engine, "TIMER", handler)` 注册回调。`handler(event, context)` 可返回 `context.cancel(order_id)` 撤销未完成订单；与行情同刻的撤单不能撤销本根 bar 已发生的成交。要在本轮撮合前撤单，请使用更早的时间戳。

行情使用序号 `0`。其他输入按时间非递减提供，同刻不同来源需指定互不冲突的序号，最多一个来源可省略。回调返回事件或调用 `context.emit(event)` 二选一。外部输入不能构造成交、订单状态、估值或快照等内部事件。

将 `cash_flow_event(timestamp, CashFlow(account_id, amount, flow_id))` 传给 `register_ashare(..., external_events=...)`。正数入金、负数出金，出金不能超过可用现金。每笔使用唯一 `flow_id`，重试复用原标识。收益率按外部资金流分段计算并连乘，从未有本金时为 `None`。

## 公司行动

使用未复权行情。日线、登记收盘和截止时间须用同一时间口径。若除息设在 09:30，日线应标记为收盘时间，不能把当天 00:00 当作收盘。将下例中的时间替换为实际交易时点，`tax_rate` 为显式模拟假设。登记时只能使用当时已知的方案。

`corporate_actions=None` 表示未接入专用数据源，空列表表示已接入但没有事件。接入该源或从其他输入确认了公司行动时，`engine.state.corporate_actions_enabled` 为真。读取异常直接中止。

```python
from base_strategy import EventEngine
from ashare_backtest_strategy import AShareState, CashDividend, register_ashare, entitlement_event

dividend = CashDividend("000001.SZ", cash_per_share=0.5, tax_rate=0.1, action_id="cash-1")
event = entitlement_event(record_close, dividend, ex_at=ex_open, settle_at=payment_time)
engine = EventEngine(state=AShareState(initial_cash=1_000_000))
register_ashare(engine, bars=bars, strategy=strategy, corporate_actions=[event])
engine.run(end=last_close)
```

- 登记日收盘按已成交持股确定权益。除息时按税前每股金额调整旧标记，税后应收计入净值，到账时转入可用现金；登记后卖清仍能收到股息。
- 送股、转增或正向拆股使用 `StockSplit(code, ratio=1.2, action_id="issue-1")`，`ratio` 是调整后股数与原股数之比。除权时调整数量与单位成本，新增股到 `settle_at` 才可卖。除权须在登记日之后、发生新交易之前，且不能叠加未上市的送转。非整数新增股数报错，不推定碎股补偿或配股政策。
- `cash_dividend_event()` 和 `stock_split_event()` 只用于按事件当时持仓立即结算的简化模拟。跨日方案用 `entitlement_event()`，同一方案重试复用 `action_id`，不要重复输入两套事件。公司行动不产生交易、手续费或换手。

## 回放、续跑和导出

`engine.run(end=...)` 包含截止时点，并将来源中截止点之后的事件保存到 `engine.pending`。`EventEngine.replay(engine.journal.events)` 只重放确认事实，不重新调用策略或撮合；续跑由调用方创建新的 `EventEngine`、重建 `AShareState`，将 `pending` 事件重新加入队列，并重新注册后续 Provider。Base runtime 不替 A 股包保存策略对象或外部迭代器状态。若在登记日截止后续跑，需将登记事件与已确认的 `ENTITLEMENT` 一并放入新的 Journal/状态，不能只从后续行情重新注册一份已过登记日的公司行动。

```python
from base_strategy import EventEngine
from ashare_backtest_strategy import AShareState, register_ashare

resumed = EventEngine(state=AShareState(initial_cash=1_000_000))
recorder = register_ashare(resumed, bars=next_bars, strategy=strategy)
resumed.run(end=next_close)
paths = recorder.export("output")
```

CSV 包含订单、成交、账户快照、已结算公司行动及外部资金流。核对净值时，将现金、持仓市值和应收股息相加。CSV 用于分析，回放和续跑使用 `engine.journal`。
