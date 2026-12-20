---
name: base-strategy
description: 提供单队列事件驱动回测引擎和可插拔结果记录。
---

# 事件驱动基础运行时

`base-strategy` 0.2.0 提供单一 `(timestamp, sequence)` 事件队列、Provider、Handler、Reducer、StateStore、Journal 和 Recorder。领域包直接装配该运行时，不通过旧 Account／Client／Exchange／Ledger 调用链适配。所有进入运行时的对象统一为 `Event`；市场规则、业务状态、撮合和评估由独立的策略后端实现。Journal 对同一 `event_id` 的重复事实做一致性检查，不同事实直接拒绝。

## 安装

先检查项目已有的 Python 包。缺少或需更新时，从 [Releases](https://github.com/ppoak/quanthub-plugins/releases) 选择 `base-strategy@版本号`，在已有 uv 项目目录安装对应 wheel：

```sh
uv add "base-strategy @ https://github.com/ppoak/quanthub-plugins/releases/download/base-strategy@<base-strategy-version>/base_strategy-<base-strategy-version>-py3-none-any.whl"
```

将命令中的版本占位符替换为实际发布版本，不带 `v`；文件名以 Release 附件为准。仅使用 Python 包无需安装插件。保留项目的 `pyproject.toml` 和 `uv.lock`，其他环境运行 `uv sync --locked`。

## 运行时契约

- `Event` 是唯一的队列对象；行情、公司行动、策略意图和确认事实都用具体 `event_type` 表达。
- `EventSource` 按时间戳非递减地提供外部事件。`EventEngine.subscribe()` 注册处理器，处理器可返回一个 Event、多个 Event 或 `None`。
- 单一优先队列严格按 `(timestamp, sequence)` 排序；sequence 只表达同一物理时间内的先后顺序。
- 同一时刻先保留显式序号。最多一个 Provider 可在该时刻省略序号，按源内顺序续号；跨源有先后要求时请指定序号。动态事件省略序号时追加到该时刻末尾。重复键直接报错。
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

## 流式运行

用生成器或迭代器工厂逐条提供事件。引擎先读每个源的首条有效事件，只读齐当前最早时间戳，每源最多预读一条后续事件。处理器返回的事件进入同一个优先队列。示例中行情后依次处理定时器和动态决策：

```python
from base_strategy import Event, EventEngine, IterableEventSource

engine = EventEngine()
ts = "2025-01-02 15:00"
engine.add_source(IterableEventSource(iter([Event("bar", ts, sequence=10)]), source_id="quotes"))
engine.add_source(IterableEventSource(iter([Event("timer", ts, sequence=20)]), source_id="clock"))
engine.subscribe("bar", lambda event, ctx: ctx.create("decision"))
engine.run()
```

策略意图是普通 Event，不代表成交。成交、现金分红到账和持仓调整等确认事件设置 `record=True` 并提供稳定的 `event_id`，由 Reducer、Journal 和 Recorder 处理。时间窗、未来事件和内存边界见[运行模型](references/framework.md)。

## 验证

发布包不包含测试脚本。开发验证使用工作树 `.tmp/` 下的临时测试文件，覆盖 Provider、同时间 sequence、动态事件、Reducer、Journal 和 Recorder；临时文件不进入 Git 和 wheel。
