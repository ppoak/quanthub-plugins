---
name: base-strategy
description: 提供单队列事件驱动回测引擎和可插拔结果记录。
---

# Base Strategy

本 skill 提供试验阶段的单队列事件驱动回测底层。`0.x` 版本不保留 Account、Client、Exchange、Ledger 兼容契约；所有进入运行时的对象统一为 `Event`。

## 安装

先检查项目已有的 Python 包。缺少或需更新时，从 [Releases](https://github.com/ppoak/quanthub-plugins/releases) 选择 `base-strategy@版本号`，在已有 uv 项目目录安装对应 wheel：

```sh
uv add "base-strategy @ https://github.com/ppoak/quanthub-plugins/releases/download/base-strategy@<base-strategy-version>/base_strategy-<base-strategy-version>-py3-none-any.whl"
```

将命令中的版本占位符替换为实际发布版本，不带 `v`；文件名以 Release 附件为准。仅使用 Python 包无需安装插件。保留项目的 `pyproject.toml` 和 `uv.lock`，其他环境运行 `uv sync --locked`。

## 运行时契约

- `Event` 是唯一的队列对象；行情、公司行动、策略意图和确认事实都用具体 `event_type` 表达。
- `EventSource` 提供外部事件，`EventEngine.subscribe()` 注册处理器，处理器只返回 Event。
- 单一优先队列严格按 `(timestamp, sequence)` 排序；sequence 只表达同一物理时间内的先后顺序。
- 未提供 sequence 的动态事件由引擎追加到该时间点的末尾；重复的 `(timestamp, sequence)` 直接拒绝。
- `EventReducer` 只应用标记为 `record=True` 的确认事件；`EventJournal` 保存确认事件并按 `event_id` 去重。
- `Recorder` 只生成结果投影，不修改 `StateStore`。

```text
EventSource
    ↓
EventQueue(timestamp, sequence)
    ↓
EventHandler ──→ Event
    ↓
recorded Event → EventReducer → StateStore
                              ├→ EventJournal
                              └→ Recorder
```

公司行动、行情、策略定时器和用户自定义输入都实现 `EventSource`，不需要修改引擎主循环。

## 一日运行

引擎启动时从每个 Provider 读取事件并放入同一个优先队列。运行循环反复取出最小的 `(timestamp, sequence)`，推进虚拟时钟，调用对应 Handler；Handler 返回的后续 Event 再进入同一个队列。不同 Provider 的事件因此自然合并，处理器生成的事件也不会绕过调度器。

```python
while engine.queue:
    event = heapq.heappop(engine.queue)
    engine.clock = event.timestamp
    for child in dispatch(event):
        engine.schedule(child)
```

策略意图不是特殊的 Command 队列对象；它是一个普通 Event。成交、现金分红到账和持仓调整等已确认结果也是普通 Event，只需设置 `record=True`，由 Reducer、Journal 和 Recorder 处理。

## 示例

[单队列事件示例](examples/example_event_runtime.py) 展示 Provider、同时间 sequence、动态事件、Reducer、Journal 和 Recorder：

```sh
uv run --locked python -m unittest discover -s "<path-to-skill>/examples" -p "example_*.py"
```
