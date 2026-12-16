---
name: factor-evaluate
description: 评估因子包或已有评分数据，计算 IC、组合收益和相关性，检查结果、绘图并更新研究文档。
---

# Factor Evaluate

用固定期限的标准化组合快速比较因子。信号日确定分层和 Top 权重，买入失败保留现金，到期按时估值。结合 `returns.csv` 的买入、卖出受限比例判断落地风险；连续账户的资金占用与撮合请使用 Strategy Lab。Rank IC 使用条件收益样本，参考相关性只使用信号日双方有效的共同截面。

运行前按 [Factor Protocol 安装说明](../factor-protocol/SKILL.md#安装)确认项目环境中已安装 `factor-protocol>=0.1.1`。`<path-to-skill>` 指本 Skill 的安装目录。

在项目根目录使用 `uv run --locked python` 运行 `scripts/run_evaluate.py`。参数默认读取 `.env`，命令行参数优先。完整参数见 `--help`，环境配置见[评估配置](references/evaluation-settings.md)。

绘图需要 `matplotlib`，项目缺少时运行 `uv add "matplotlib>=3.9.0"`。默认设置见[配置示例](assets/.env.example)，只将需要调整的项写入项目 `.env`。

## 用法

单次运行选择以下一种方式：

- `--factor-package <name>`：按包名读取项目 `ARTIFACTS` 下 `factor_data/<name>/` 的因子值。运行前读取所选评估根中该包、该列的验证结果，验证范围须覆盖评估区间。代码和数据身份由 Calculate 维护。
- `--factor-data <directory> --factor-column <column>`：直接读取评分目录中的日度 Parquet。数据须含 `date, code` 和指定的评分列，不需要因子名称、源码包或验证记录。
- `--target active`：按项目注册表 `active` 批量评估登记的包和列，不按包名前缀过滤。注册表缺失或为空时报错，不回退到扫描所有包。

三种方式互斥。单个包默认评估全部声明列，可用 `--factor-column` 选列；要评估其他目录，直接用 `--factor-data`。直接评分需用 `--reference-factor` 指定参考因子，否则不计算参考相关性；因子包缺省使用项目的 `barra_cne5_styles` 和注册表 `core` 集合，也可用 `--reference-factor` 明确选择已有参考因子。

`--direction` 指定方向，默认 `auto`，参数值不区分大小写：

| 参数 | 含义 |
| --- | --- |
| `positive` | 高分为多头，适用于预测收益等已知方向的评分。 |
| `negative` | 低分为多头。 |
| `auto` | 按训练期原始 IC 均值定方向：大于零取高分，否则取低分；缺少有效训练期 IC 时报错。 |

方向对全部处理方式生效，写入评估配置。测试期不参与定方向。修改方向后重新计算。

只在已有因子分区的调仓日作决定：有有效信号则调仓，没有有效信号则清仓，计入卖出换手和费用。尚未计算的日期不产生调仓决定；后续行情仍用于此前信号的成交和结算。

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
| `readme` | 逐列更新因子包 README 第 8 节，并核对第 4 节的包级验收项 |

README 只回写本次选中的列；`--target active` 不补写未登记列，`--factor-column` 不改其他列的原记录。所选列的指标、验证和总览图齐备才记为 `complete`；某列失败只在该行记 `fail` 和原因，其他列继续处理，命令最终返回非零。第 4 节第 7 项按**全部声明列**验收：即使本次选列全部成功，未选列缺少完整记录、有效产物或总览图，或各列评估参数不一致，也不勾选。

```sh
# Evaluate a package, check results, plot and update its README.
uv run --locked python "<path-to-skill>/scripts/run_evaluate.py" --factor-package market_cap --operation evaluate --operation check --operation plot --operation readme

# Evaluate the active registry selection.
uv run --locked python "<path-to-skill>/scripts/run_evaluate.py" --target active

# Calculate IC for an existing score column.
uv run --locked python "<path-to-skill>/scripts/run_evaluate.py" --factor-data artifacts/compositions/study/run_example/signals --factor-column score --task ic

# Evaluate a score directory directly.
uv run --locked python "<path-to-skill>/scripts/run_evaluate.py" --factor-data artifacts/compositions/study/run_example/signals --factor-column score --artifacts artifacts/evaluations/run_example --direction positive

# Plot existing complete results.
uv run --locked python "<path-to-skill>/scripts/run_evaluate.py" --factor-data artifacts/compositions/study/run_example/signals --factor-column score --artifacts artifacts/evaluations/run_example --operation plot
```

## 注意事项

- 日期须满足 `begin <= train_end < validation_end < end`。训练定向和验证选参只使用各自区间内发出信号、且在截止日前已退出的收益。组合跨区间连续运行。
- `--end` 是请求的最后行情日，省略时使用行情尾日。若请求超出行情，按可用行情计算；提示同时给出请求日期、实际行情范围和可结算的最后信号日。派生日期不写入配置。
- 两种输入共用同一评估根：依次取 `--artifacts PATH`、项目 `ARTIFACTS`（进程环境优先于 `.env`）、工作目录下的 `artifacts/`。直接评分写到 `<根>/<列>/`；因子包和 `--target active` 写到 `<根>/<包>/<列>/`。检查、绘图和 README 均从同一根读取。
- 完整评估一起提交三份 CSV 和配置。单项任务可补齐同一数据和参数的结果，但不能覆盖项目默认评估根里的完整因子包结果。若列目录与已有包或数据集目录重名，换一个 `--artifacts` 根，不要删除已有目录。文件说明见[评估产物](references/evaluation-artifacts.md)。
- Evaluate 只负责完整评估。指定 `--begin` 或 `--end` 时，对该区间按当前参数重新生成结果；未指定时使用当前可用数据全量评估。生产增量更新由 Factor Update 负责，不在 Evaluate 中提供续算或重建模式。
- 直接评分不能使用 `readme`。是否采用或发布因子由用户判断。
- `--artifacts` 只选评估输出，不改评分、因子数据或行情的输入位置。相对的 `--factor-data` 和 `--artifacts` 都从业务工作目录解析，绝对路径直接使用。例如，即使 `.env` 设置 `ARTIFACTS=alternate-output`，显式 `--artifacts artifacts/reports` 仍写到工作目录下的 `artifacts/reports/`。若为因子包另选评估根，先让 Factor Validate 将审计写入同一根。
- `--artifacts '~/factor reports'` 中的 `~` 未经 shell 展开，表示业务工作目录下名为 `~` 的子目录。要写入用户主目录，可传 `--artifacts "$HOME/factor reports"`。进程环境和 `.env` 中的 `ARTIFACTS` 仍会展开开头的 `~/`。
- 从其他目录启动时，用 `uv run --project /path/to/env-project --directory /path/to/research python /path/to/run_evaluate.py ...` 选择环境和研究目录。单独检查或绘图时沿用相同输入和输出目录。

## 问题处理

先读终端错误和对应列的 `config.json`。

- 代码、数据或验证记录不一致：核对包名与目录；按原因重新 Calculate 或 Validate 后再评估。
- 日期不足或缺少输入：检查行情、行业、参考因子及评估区间，行情需覆盖收益退出日。可结算信号日缺少行业映射时会指出日期并停止，补齐后再运行，避免把缺少中性化样本的结果当作完整评估。
- 结果缺失、文件损坏或输入参数不一致：根据报错恢复结果，或重新运行完整 Evaluate。生产目录的增量更新由 Factor Update 报告原因。
- 内存或临时空间不足：降低 `--workers`、`--threads` 或批次大小，检查临时目录空间。
- 绘图或 README 更新失败：先用 `--operation check` 检查结果，再核对绘图依赖、总览图、README 模板标记和文件写入权限。
