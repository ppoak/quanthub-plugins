# 单队列事件驱动运行模型

## 模块

| 模块 | 核心职责 |
|---|---|
| `event.py` | 定义唯一队列对象 `Event` |
| `provider.py` | 定义 `EventSource`、`BaseEventSource` 和可迭代 Provider |
| `handler.py` | 定义 Handler / Reducer 协议、基础 Handler / Reducer 和注册表 |
| `engine.py` | 维护队列、虚拟时钟和运行生命周期 |
| `journal.py` | 保存确认事件并按 `event_id` 去重、检查事实冲突 |
| `state.py` | 保存由 Reducer 更新的当前状态 |
| `recorder.py` | 生成结果投影 |

所有运行对象统一为 `Event`。事件只包含业务时间、同时间顺序 `sequence`、类型和 payload。策略意图、订单接受、成交、现金分红和持仓调整由不同 `event_type` 表达，而不是由不同队列类型表达。模块按职责拆分，`engine.py` 不拥有业务事件定义。

## 事件循环

```text
EventSource → EventQueue(timestamp, sequence) → EventHandler → Event
                                                        ↓
                                    recorded Event → Reducer → StateStore
                                                        ↓
                                                EventJournal / Recorder
```

1. 启动时从每个非空来源取一条窗口内事件作为游标。比较各游标和队首的时间戳，推进到最早时刻。
2. 只补读命中该时刻的来源，读齐该时刻的全部输入，保留各源下一时刻的第一条。先保留所有显式序号，再给省略序号的输入续号。
3. 从唯一的事件堆按 `(timestamp, sequence)` 逐条派发，Handler 返回的 Event 经 `schedule()` 进入同一个堆；每个时间戳排空后执行领域 finalizer，再排空 finalizer 产生的事件。同一时刻处理完毕即删除对应的序号索引。队列为空但仍有源时继续推进。

## Provider 与动态事件

`EventSource.events(start=..., end=...)` 按时间戳非递减地产出 Event。同一时间戳内显式序号可以乱序。`run()` 的时间窗只过滤来源，包含两个端点，遇到第一条超过上界的事件即停止该源。自定义 Provider 应尽量在读取时下推时间窗。时间倒退、非法输入和读取异常会中止运行，关闭可关闭的迭代器，已执行的归约不回滚。

`sequence` 是非负整数。多个来源在同一时刻都省略序号时无法判断先后，引擎会报错；用显式序号表达业务顺序。若只有一个来源省略序号，其自动事件按该源输出顺序排在显式序号之后。重复键、回插过去的时间或当前及更早的序号均报错。

例如当前时刻已有序号 10、30，处理 10 时可指定 20 插入，或省略序号以分配 31。对于尚未到达的时间戳，`schedule()` 和 `ctx.emit()` 返回的自动事件暂时保留 `sequence=None`。到达该时刻后，先确定 Provider 的序号，再按提交顺序给待定事件续号；Handler 只收到序号已确定的事件。

调度内存取决于活跃源数、当前时间戳的事件数和已提交的未来事件数。同一时间戳必须是有限批次。`IterableEventSource` 不复制输入集合；传入整段行情列表、策略保留历史、内存 Journal 保存事件及去重 ID、Recorder 保留投影，均会额外占用内存。

## 状态与记录

确认事件使用 `record=True`，先经对应 Reducer 更新 `StateStore`，再写入 `EventJournal` 并通知 `Recorder`。Journal 保存可回放的规范事件；Recorder 只生成结果投影。没有公司行动 Provider 时，基础行情 Provider 仍可独立运行。
