---
name: factor-update
description: 补齐已有因子的最新数据，刷新验证、评估和总览图，并按需更新 README。
---

# Factor Update

运行前检查[项目环境](../factor-protocol/SKILL.md#安装)和[评估依赖](../factor-evaluate/SKILL.md)。首次计算、补算历史或重建数据，使用 Factor Calculate。生产增量更新直接调用 Evaluate 的底层增量引擎，不通过 Evaluate 的 refresh、daily-update 或 rebuild CLI 模式。

## 使用

从项目根目录运行。`<path-to-skill>` 替换为本技能的安装目录。

`--target` 可以填写因子包名，也可以填写项目 schema 中的组名，例如 active、core。同名时优先按组处理；每个包的全部列一起更新。

先预览更新计划，不修改数据和文档。预览会核对已有评估的因子身份、配置和三份 CSV 的内容哈希；若评估失效，先运行 Factor Evaluate，不要把结果当作已是最新：

```sh
uv run --locked python "<path-to-skill>/scripts/run_update.py" --target active --dry-run
```

更新数据、验证、评估和总览图，保存运行记录：

```sh
uv run --locked python "<path-to-skill>/scripts/run_update.py" --target active
```

需要同时更新 README 时：

```sh
uv run --locked python "<path-to-skill>/scripts/run_update.py" --target market_cap --task update --task readme
```

只用已有结果更新 README，不重新计算：

```sh
uv run --locked python "<path-to-skill>/scripts/run_update.py" --target market_cap --task readme
```

## 定时调度

Factor Update 自己提供独立调度器，不并入数据库维护调度器。调度器到点后直接调用同目录的 `run_update.py`，默认更新 schema 中的 `active` 组，并继续使用各因子 README 中已通过的 Benchmark 资源配置。

查看调度配置：

```sh
uv run --locked python "<path-to-skill>/scripts/scheduler.py" --list-jobs
```

立即执行一次：

```sh
uv run --locked python "<path-to-skill>/scripts/scheduler.py" --run-once
```

只预览一次更新计划：

```sh
uv run --locked python "<path-to-skill>/scripts/scheduler.py" --run-once --dry-run
```

长期运行调度器：

```sh
uv run --locked python "<path-to-skill>/scripts/scheduler.py"
```

调度器从进程环境读取下列设置。如果保存在项目 `.env` 中，在上述命令的 `python` 前加 `--env-file .env`：

```dotenv
FACTOR_UPDATE_SCHEDULE_TIME=21:00
FACTOR_UPDATE_SCHEDULE_DAYS=weekday
FACTOR_UPDATE_TIMEZONE=Asia/Shanghai
FACTOR_UPDATE_TARGET=active
FACTOR_UPDATE_LOG_FILE=.tmp/factor_update/scheduler.log
FACTOR_UPDATE_LOCK_FILE=.tmp/factor_update/scheduler.lock
FACTOR_UPDATE_UPSTREAM_READY_FILE=.tmp/database-maintenance/upstream_ready.json
FACTOR_UPDATE_REQUIRE_UPSTREAM_READY=1
```

设置 `FACTOR_UPDATE_REQUIRE_UPSTREAM_READY=1` 后，调度器只在上游就绪标记的 `status=success` 且 `target_date` 为当天时运行。未设置或设为 `0` 时直接按时间执行。运行中的任务会创建锁文件，避免同一项目重叠启动。调度器日志默认写入 `.tmp/factor_update/scheduler.log`。

## 参数

| 参数 | 用途 |
| --- | --- |
| `--target` | 必填，指定因子包或组名 |
| `--task` | 默认 update；可重复填写 update、readme，固定先更新再写文档 |
| `--dry-run` | 只预览，可用于任意任务组合 |
| `--threads` | 选择 Benchmark 已通过的线程数 |
| `--memory-limit` | 选择 Benchmark 已通过的内存限制 |
| `--compute-batch-days` | 选择 Benchmark 已通过的每批交易日数 |
| `--temp-directory` | 临时文件目录，默认由脚本安排 |

调度器参数为 `--schedule-time`、`--schedule-days`、`--timezone`、`--run-once`、`--date`、`--dry-run`、`--list-jobs`、`--log-file`、`--lock-file` 和 `--upstream-ready-file`。长期部署只需保持 scheduler 进程运行，手动补跑使用 `--run-once`。

通常不需要指定资源参数。脚本从各因子 README 的 Benchmark 表中选择最快的成功配置；手动指定时也必须匹配已通过的组合。记录缺失、不完整或格式无法识别时，先完成 Factor Benchmark，不自行猜测配置。计算、验证和评估使用所选线程与内存，后续阶段若资源不足，先处理失败再重试。

日更从 `$ARTIFACTS/factor_data/<factor>/` 读取物化数据，在 `$ARTIFACTS/<factor>/<column>/` 核对审计、续算评估和刷新图表；独立输出的试验结果不参与生产更新。路径配置见 [Factor Protocol](../factor-protocol/SKILL.md#项目路径配置)。

## 更新规则

脚本从已有因子最后一个输出日之后，按源数据的可用交易日期补算；常规验证抽取新增输出最近的样本日。某列某日有记录但评分全空时，该日不受常规抽样上限排除：按当日完整横截面逐只复算，并带上该列最近一次已验证的非空样本作对照。没有当天记录不代表清仓。验证通过后才刷新评估和总览图。没有新增计算时，仍会检查已有验证和评估，必要时重试；验证失败后重试会包含上次未通过的起始日，之后新到的数据不能跳过它。

日更只追加新分区。Calculate 提交时核对数据身份，Evaluate 使用 Validate 的通过记录和已有评估参数，按各指标已处理的因子信号和可用行情续算，不按收益表尾日推断进度。只增加行情时仅结算此前尚未成熟的信号；输入不变时保留已有结果。原 `hold` / `liquidate` 产物须用完整 Evaluate 重建后才能日更。评估参数变化或旧结果不可复用时，停止刷新并报告原因。历史因子数据修订后，先验证并重建受影响的评估结果，再恢复日更。

默认不改 README，只有选择 readme 任务才写入评估结果和运行记录。`--dry-run` 下只预览，不执行写操作。

## 失败处理

- Benchmark 记录不完整：先运行 Factor Benchmark。
- 因子定义、输出列或历史数据需要修订时，先用 Factor Calculate 处理受影响范围。评估参数变化或旧结果不可复用时，先用 Factor Evaluate 重新建立评估结果。
- 计算、验证或评估失败：查看报错，修复原因后重试，不跳过失败步骤。已提交的数据不会因后续失败自动撤销。
- 仅文档写回失败：使用 `--task readme` 重试，无需重新更新数据。

检查所有目标的执行结果，全部成功后才算本次更新完成。
