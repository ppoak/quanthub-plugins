
# A 股回测流程

通过 `AShareBacktest` 将行情、策略、定时器和外部事件放入同一个 `EventEngine`。A 股交易规则由后端处理器和撮合服务实现；状态只由 `record=True` 的确认事实归约，`EventJournal` 是回放依据，`AShareLedger` 是结果投影。

同一证券在每根 bar 中共享成交量上限，按订单队列顺序分配给所有账户；只有实际成交扣减额度，下一根 bar 重新计量。

每日事件顺序应保持明确：先撮合上一轮提交的订单，再由 `VALUATION` 事件更新持仓估值，之后由策略提交本轮信号。新订单不会在同一 bar 再次撮合。卖出所得只能影响后续 bar 的现金预算；公司行动使用独立事件，不计入普通成交、佣金或换手。

~~~python
from ashare_backtest_strategy import (
    AShareBacktest,
    AShareLedger,
    FixedRateCommission,
)
start = bars[0][0]
class Strategy:
    def on_bar(self, bar, context):
        # Current bar is observable; the returned intent is matched next bar.
        if context.now == start:
            return [context.order("000001.SZ", "BUY", 100)]
        return ()

result = AShareBacktest(
    bars,
    strategy=Strategy(),
    initial_cash=1_000_000,
    commission=FixedRateCommission(rate=0.0003, min_commission=5.0, stamp_duty=0.001),
).run()
orders = result.ledger.orders_frame()
executions = result.ledger.executions_frame()
metrics = result.evaluate()
result.ledger.export(".tmp/output")
~~~

行情表以证券代码为索引，包含 `open`、`high`、`low`、`close` 和 `volume`。输出写入 `.tmp/` 或 `output/` 等已忽略目录，不要硬编码机器专属的数据路径。缺失行情源或行情读取异常会直接失败，不转换为空源。

订单在撮合前按当前 bar 时间检查有效期，`timestamp > valid_until` 时记为 `EXPIRED`。`STOPLIMIT` 触发后按限价条件继续等待成交；`TARGETLIMIT` 在触发后的下一根 bar 开始检查限价条件。部分成交的剩余数量沿用同一有效期。

默认下单数量按 `lot_size=100` 向下取整，并执行 T+1 可卖数量限制。交易所使用下一根 bar 撮合队列中的订单。策略通过 `context.order()` 提交交易意图，不直接修改订单、持仓、成交或账本事实。

估值事件只更新已有持仓的有效收盘价。通过 `orders_frame()`、`executions_frame()`、`snapshots_frame()` 和 `actions_frame()` 导出投影；`AShareBacktest.replay(result.journal, initial_cash=...)` 使用同一组 Reducer 回放确认事实，不重新运行策略或撮合。

可运行的策略路径见 [SKILL.md](../SKILL.md) 和 `examples/example_strategy_loop.py`；临时行为检查位于工作树 `.tmp/ashare_check/`，不属于发布物。检查订单与成交关联、成交时点、手续费、现金、持仓、净值及回放终态一致。

`STOP` 与 `TARGET` 在开盘已满足触发条件时使用开盘价，盘中触发时使用触发价，并应用滑点。明确提供的 `volume` 须为有限正数才可成交；省略该字段的简化行情示例按订单剩余数量撮合。
