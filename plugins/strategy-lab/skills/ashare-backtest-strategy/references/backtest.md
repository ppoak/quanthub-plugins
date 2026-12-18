# A 股回测流程

`AShareBacktest` 把行情、策略、定时器和外部事件送入同一个 `EventEngine`，按 `(timestamp, sequence)` 派发。策略返回意图，撮合器产生确认事实，归约器更新账户和订单。`result.journal` 保存事实，`result.ledger` 提供查询和导出。入门见[运行策略](../SKILL.md#运行策略)。

## 交易时点和约束

1. 每个时间戳只提供一张全市场行情表。先按挂单顺序撮合前单，同一证券共享本根 bar 的成交量，只有实际成交消耗额度。先成交的卖单净回款可供排在后面的买单使用，不能预支后序卖单的款项。
2. 用当前有效收盘价估值。缺少有效收盘价时保留持仓最近的有效标记，不把缺失值当零。策略随后读取 `context.state.account` 和 `context.state.orders`，返回 `Event`、`OrderIntent`、它们的可迭代对象或 `None`。同刻衍生事件结算后生成快照。
3. 新单最早在下一根 bar 撮合。默认每手 100 股，向下取整；卖出可把已有零股一次卖完。T+1 按交易日期限制当日买入量，`context.state.account.available_quantity(code)` 还会扣除尚未上市的送转股。

- 提供 `suspended` 和 `st` 标志时，任一为真均不触发或成交。`UNQUALIFIED` 保留挂单，恢复可交易后继续撮合。每根 bar 先检查 `timestamp > valid_until`，超期记为 `EXPIRED`。部分成交的剩余数量沿用同一有效期。
- 市价单基准为开盘价，缺有效开盘价不成交。`volume` 以股计，非正或无效值不成交；省略整列表示不限制成交量，仅适用于简化模拟。
- `STOP`、`TARGET` 在开盘已触发时使用开盘价，否则用盘中触发价。`STOPLIMIT` 在盘中首次触发时，如果无法确认触发后满足限价，只记触发，等待后续 bar；`TARGETLIMIT` 从触发后的下一根 bar 起检查限价。滑点后仍受限价约束。
- 省略费用和滑点策略时按零费用、零滑点模拟。`FixedRateCommission` 每笔取按费率计算的佣金与最低佣金中的较大值，卖出另计显式传入的 `stamp_duty`。`order.executed_price` 为成交额除以成交股数，费用单列。`VolumeShareSlippage()` 根据订单参与量向 bar 的高价或低价移动。

## 定时器和资金流

在 `run()` 前调用 `bt.add_source(TimerProvider([(timestamp, payload)], sequence=20))`，用 `bt.subscribe("TIMER", handler)` 注册回调。`handler(event, context)` 可返回 `context.cancel(order_id)` 撤销未完成订单；与行情同刻的撤单不能撤销本根 bar 已发生的成交。要在本轮撮合前撤单，请使用更早的时间戳。

行情使用序号 `0`。其他输入按时间非递减提供，同刻不同来源需指定互不冲突的序号，最多一个来源可省略。回调返回事件或调用 `context.emit(event)` 二选一。外部输入不能构造成交、订单状态、估值或快照等内部事件。

将 `cash_flow_event(timestamp, CashFlow(account_id, amount, flow_id))` 放入 `external_events`。正数入金、负数出金，出金不能超过可用现金。每笔使用唯一 `flow_id`，重试复用原标识。收益率按外部资金流分段计算并连乘，从未有本金时为 `None`。

## 公司行动

使用未复权行情。日线、登记收盘和截止时间须用同一时间口径。若除息设在 09:30，日线应标记为收盘时间，不能把当天 00:00 当作收盘。将下例中的时间替换为实际交易时点，`tax_rate` 为显式模拟假设。登记时只能使用当时已知的方案。

`corporate_actions=None` 表示未接入专用数据源，空列表表示已接入但没有事件。接入该源或从其他输入确认了公司行动时，`evaluate()` 中的 `corporate_actions_enabled` 为真。读取异常直接中止。

```python
from ashare_backtest_strategy import AShareBacktest, CashDividend, entitlement_event

dividend = CashDividend("000001.SZ", cash_per_share=0.5, tax_rate=0.1, action_id="cash-1")
event = entitlement_event(record_close, dividend, ex_at=ex_open, settle_at=payment_time)
bt = AShareBacktest(bars, strategy=strategy, initial_cash=1_000_000, corporate_actions=[event])
result = bt.run(end=last_close)
```

- 登记日收盘按已成交持股确定权益。除息时按税前每股金额调整旧标记，税后应收计入净值，到账时转入可用现金；登记后卖清仍能收到股息。
- 送股、转增或正向拆股使用 `StockSplit(code, ratio=1.2, action_id="issue-1")`，`ratio` 是调整后股数与原股数之比。除权时调整数量与单位成本，新增股到 `settle_at` 才可卖。除权须在登记日之后、发生新交易之前，且不能叠加未上市的送转。非整数新增股数报错，不推定碎股补偿或配股政策。
- `cash_dividend_event()` 和 `stock_split_event()` 只用于按事件当时持仓立即结算的简化模拟。跨日方案用 `entitlement_event()`，同一方案重试复用 `action_id`，不要重复输入两套事件。公司行动不产生交易、手续费或换手。

## 回放、续跑和导出

`run(end=...)` 包含截止时点。未指定上界时会处理已调度的未来事件，包括最后一根行情之后的到账。`AShareBacktest.replay(result.journal, initial_cash=...)` 只重放确认事实，不重新调用策略或撮合。

```python
resumed = AShareBacktest.restore(
    result.journal, bars=next_bars, strategy=strategy, initial_cash=1_000_000,
).run(end=next_close)
paths = resumed.ledger.export("output")
```

续跑使用内存日志重建持仓、现金、未完订单及已登记的权益。`journal.pending` 保存截止之后的已调度事件。调用方须提供 `journal.through` 之后的行情和外部输入，重新注册订阅，沿用原费用、滑点策略和策略自身状态。日志不保存外部迭代器或任意策略的内部状态。

CSV 包含订单、成交、账户快照、已结算公司行动及外部资金流。核对净值时，将现金、持仓市值和应收股息相加；`evaluate()["turnover"]` 只汇总实际成交额。CSV 用于分析，回放和续跑使用 `result.journal`。
