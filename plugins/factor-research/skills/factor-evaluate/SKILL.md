---
name: factor-evaluate
description: 评估因子包或已有评分数据，计算 IC、组合收益和相关性，检查结果、绘图并更新研究文档。
---

# Factor Evaluate

运行前按 [Factor Protocol 安装说明](../factor-protocol/SKILL.md#安装)检查项目已有环境和依赖。`<path-to-skill>` 指本 Skill 的安装目录。

在项目根目录使用 `uv run --locked python` 运行 `scripts/run_evaluate.py`。参数默认读取 `.env`，命令行参数优先。完整参数见 `--help`，环境配置见[评估配置](references/evaluation-settings.md)。

绘图需要 `matplotlib`，项目缺少时运行 `uv add "matplotlib>=3.9.0"`。默认设置见[配置示例](assets/.env.example)，只将需要调整的项写入项目 `.env`。

## 用法

选择一种输入：

- `--factor-package <name>`：评估因子包。运行前读取已有验证结果，验证范围须覆盖评估区间。代码和数据身份由 Calculate 维护。
- `--factor-data <directory> --factor-column <column>`：直接读取评分目录中的日度 Parquet。数据须含 `date, code` 和指定的评分列，不需要因子名称、源码包或验证记录。
- `--all-alpha`：评估已注册的全部非 Barra alpha 因子包。

三种选择互斥。因子包默认评估全部声明列，可用 `--factor-column` 选择列；包名与数据目录名不同时，用 `--storage-factor-name` 指定目录名。直接评分需用 `--reference-factor` 指定参考因子，否则不计算参考相关性；因子包缺省使用项目的 `barra_cne5_styles` 和注册表 `core` 集合，也可用 `--reference-factor` 明确选择已有参考因子。

`--direction` 指定方向，默认 `auto`，参数值不区分大小写：

| 参数 | 含义 |
| --- | --- |
| `positive` | 高分为多头，适用于预测收益等已知方向的评分。 |
| `negative` | 低分为多头。 |
| `auto` | 按训练期原始 IC 均值定方向：大于零取高分，否则取低分；缺少有效训练期 IC 时报错。 |

方向对全部处理方式生效，写入评估配置。测试期不参与定方向。修改方向后重新计算。

`--missing-signal` 控制计划调仓日没有有效因子值时的处理方式。默认 `hold`，保留原持仓和现金，按行情更新净值。`liquidate` 在计划调仓日平仓并计入卖出成本，下次有信号时从现金建仓。续算使用已经保存的设置。

`--task` 选择计算内容，可重复传入，省略时计算全部三项：

| 参数 | 内容 | 文件 |
| --- | --- | --- |
| `ic` | 日度 Rank IC | `ic.csv` |
| `portfolio` | 分层及 Top 组合的收益、换手、成本和净值 | `returns.csv` |
| `correlation` | 与参考因子的相关性 | `correlation.csv` |

`--operation` 选择操作，可重复传入，按下表顺序执行。省略时只计算；单独检查、绘图或更新文档不会重新计算。

| 参数 | 操作 |
| --- | --- |
| `evaluate` | 计算所选任务 |
| `check` | 检查完整结果及其使用的数据 |
| `plot` | 检查完整结果并生成总览图 |
| `readme` | 更新因子包 README 第 8 节和评估验收项，需完整指标和总览图 |

```sh
# Evaluate a package, check results, plot and update its README.
uv run --locked python "<path-to-skill>/scripts/run_evaluate.py" --factor-package market_cap --operation evaluate --operation check --operation plot --operation readme

# Calculate IC for an existing score column.
uv run --locked python "<path-to-skill>/scripts/run_evaluate.py" --factor-data artifacts/compositions/study/run_example/signals --factor-column score --task ic

# Evaluate a score directory directly.
uv run --locked python "<path-to-skill>/scripts/run_evaluate.py" --factor-data artifacts/compositions/study/run_example/signals --factor-column score --output-dir artifacts/evaluations/run_example --direction positive

# Plot existing complete results.
uv run --locked python "<path-to-skill>/scripts/run_evaluate.py" --factor-data artifacts/compositions/study/run_example/signals --factor-column score --output-dir artifacts/evaluations/run_example --operation plot
```

## 注意事项

- 日期须满足 `begin <= train_end < validation_end < end`。训练定向和验证选参只使用各自区间内发出信号、且在截止日前已退出的收益。组合跨区间连续运行。
- `--end` 是可使用的最后行情日，省略时使用行情尾日。超过行情尾日会报错并列出最大日期。若执行滞后和持有期使部分调仓尚不能结算，程序会提示实际可结算的最后调仓日。因子停止出分后，IC 和相关性不补值，已有组合仍按 `hold` 或 `liquidate` 规则结算。
- 直接评分的结果保存到 `<output-dir>/<column>/`，默认目录为 `$ARTIFACTS/factor_evaluation`。因子包默认保存到 `$ARTIFACTS/factor_zoo/<name>/<column>/`。完整评估一起提交三份 CSV 和配置。单项任务可补齐同一数据和参数下的结果，不能覆盖因子包默认目录里的完整结果。文件说明见[评估产物](references/evaluation-artifacts.md)。
- Evaluate 只负责完整评估。指定 `--begin` 或 `--end` 时，对该区间按当前参数重新生成结果；未指定时使用当前可用数据全量评估。生产增量更新由 Factor Update 负责，不在 Evaluate 中提供续算或重建模式。
- 直接评分不能使用 `readme`。是否采用或发布因子由用户判断。
- `--factor-data` 的相对路径以 `--project-root` 为基准。评估只读取评分目录；单独检查或绘图时沿用相同输入和输出目录。

## 问题处理

先读终端错误和对应列的 `config.json`。

- 代码、数据或验证记录不一致：核对包名与目录；按原因重新 Calculate 或 Validate 后再评估。
- 日期不足或缺少输入：检查行情、行业、参考因子及评估区间，行情需覆盖收益退出日。
- 结果缺失、文件损坏或计算口径变化：根据报错恢复结果，或重新运行完整 Evaluate。生产目录的增量更新由 Factor Update 报告原因。
- 内存或临时空间不足：降低 `--workers`、`--threads` 或批次大小，检查临时目录空间。
- 绘图或 README 更新失败：先用 `--operation check` 检查结果，再核对绘图依赖、总览图、README 模板标记和文件写入权限。
