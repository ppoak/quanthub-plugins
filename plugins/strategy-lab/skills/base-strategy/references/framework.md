# 单队列事件驱动运行模型

## 模块

| 模块 | 核心职责 |
|---|---|
| `events.py` | 定义唯一队列对象 `Event` |
| `providers.py` | 定义 `EventSource`、`BaseEventSource` 和可迭代 Provider |
| `handlers.py` | 定义 Handler / Reducer 协议、基础 Handler / Reducer 和注册表 |
| `engine.py` | 维护队列、虚拟时钟和运行生命周期 |
| `journal.py` | 保存确认事件并按 `event_id` 去重 |
| `state.py` | 保存由 Reducer 更新的当前状态 |
| `recorders.py` | 生成结果投影 |

所有运行对象统一为 `Event`。事件只包含业务时间、同时间顺序 `sequence`、类型和 payload。策略意图、订单接受、成交、现金分红和持仓调整由不同 `event_type` 表达，而不是由不同队列类型表达。模块按职责拆分，`engine.py` 不拥有业务事件定义。

## 事件循环

```text
EventSource → EventQueue(timestamp, sequence) → EventHandler → Event
                                                        ↓
                                    recorded Event → Reducer → StateStore
                                                        ↓
                                                EventJournal / Recorder
```

```python
while engine.queue:
    event = heapq.heappop(engine.queue)
    engine.clock = event.timestamp
    for child in dispatch(event):
        engine.schedule(child)
```

队列的业务排序只有 `(event.timestamp, event.sequence)`。技术计数器只防止 Python 比较 payload，不参与业务排序；重复序号直接报错。处理器返回未指定 sequence 的子事件时，引擎将它追加到同一时间点的末尾。

## Provider 与动态事件

每个 Provider 通过 `EventSource.events()` 提供事件。引擎启动时将所有 Provider 的事件放入同一个优先队列；处理事件产生的子事件再次调用 `schedule()`，不使用第二套命令、定时器或事实队列。公司行动和策略定时器只是不同来源的普通 Event。

## 状态与记录

确认事件使用 `record=True`，先经对应 Reducer 更新 `StateStore`，再写入 `EventJournal` 并通知 `Recorder`。Journal 保存可回放的规范事件；Recorder 只生成结果投影。没有公司行动 Provider 时，基础行情 Provider 仍可独立运行。
