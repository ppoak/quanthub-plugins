# 评估产物

直接评分的结果保存在 `<output-dir>/<column>/`，默认使用 `$ARTIFACTS/factor_evaluation/<column>/`；因子包默认保存在 `$ARTIFACTS/factor_zoo/<name>/<column>/`。计算、绘图和文档操作见 [Factor Evaluate](../SKILL.md)，参数见[评估配置](evaluation-settings.md)。

三类指标都按 `variant` 区分：`raw` 为原始因子值，`neutralized` 为去除行业和市值影响后的值，`rolling_mean` 为中性化值的滚动均值。窗口和行业层级由评估参数指定。

## ic.csv：因子与未来收益的关系

| 字段 | 含义 |
| --- | --- |
| `date`、`variant` | 信号日、因子处理方式；两者共同确定一条记录 |
| `ic` | 当日因子排名与未来收益排名的相关系数，即 Rank IC |
| `observations` | 参与计算的股票数 |
| `exit_date` | 持有期结束的交易日，用来判断训练或验证截止时收益是否已知 |

股票数至少为 3，结果须为有限数值。只有入场时非 ST、未停牌、价格严格处于涨跌停价之间，且入场、退出价格有效的股票参与计算。训练定向和验证选参只取当期信号，且退出日须在当期截止日或之前。

## returns.csv：组合收益和换手

每条记录由 `date, variant, portfolio_id, layer` 确定。

| 字段 | 含义 |
| --- | --- |
| `date`、`variant` | 信号日和因子处理方式 |
| `portfolio_id` | 持有期不同起点对应的组合编号 |
| `layer` | 从低分到高分的分层编号 |
| `gross_return`、`net_return_5bps` | 分层组合的毛收益和扣除交易成本后的收益 |
| `gross_return_nav`、`net_return_5bps_nav` | 分层组合的毛、净累计净值 |
| `turnover`、`holdings`、`observations` | 分层组合换手率、持股数和有效收益样本数 |
| `top_gross_return`、`top_net_return_5bps` | Top 组合的毛、净收益 |
| `top_gross_return_nav`、`top_net_return_5bps_nav` | Top 组合的毛、净累计净值 |
| `top_turnover`、`top_holdings`、`top_observations` | Top 组合换手率、持股数和有效收益样本数 |

组合等权持有。Top 选择高分端还是低分端，由训练期原始因子的平均 IC 决定，测试期不参与选择。Top 字段在同日、同种处理方式、同一组合的各层重复，统计前按 `(date, variant, portfolio_id)` 去重。

首次建仓换手率为 1，之后用同一组合上次实际调仓后的持仓推算本期调仓前权重，再与本期目标权重比较。训练、验证和测试之间继续使用这套持仓。换手率范围为 `[0, 2]`。交易成本为成交前组合市值的 `turnover × 0.0005`。通常净收益为 `gross_return - turnover × 0.0005`。若中间有未计算的调仓日，下次有决定时先计入原持仓从上次估值到成交的损益，再按成交时的市值计费；未计算日不另造调仓记录。换手率保存在本文件，不另设 CSV。

持有期为 N 个交易日时，按入场日在交易日历中的位置分成 N 条错开的组合序列，各自累计净值。已建仓后，计划调仓日已有因子分区但无有效信号时清仓，记录卖出换手和费用；因子尚未计算则不生成调仓记录。缺信号行的 `observations` 为零。持有期间若个别证券无当日有效价格，沿用其最后有效价格估值。清仓使用执行日价格。

## correlation.csv：与参考因子的关系

| 字段 | 含义 |
| --- | --- |
| `date`、`variant`、`reference_factor` | 信号日、因子处理方式和参考因子；三者共同确定一条记录 |
| `correlation` | 当日因子排名与参考因子排名的相关系数 |
| `observations` | 同时有有效数据的股票数，至少为 3 |

沿用 IC 和组合评估的股票范围。未指定参考因子时保留表头，不生成数值记录。

## config.json：本次评估的记录

- `factor` 记录因子包名和因子列。显式指定评分目录或替代数据目录时，`input` 记录该输入。
- `parameters` 记录评估的实际参数，包括起始日、样本划分和收益口径。`portfolio_accounting` 的值为 `computed_signal_v3`。续算时使用与已保存结果一致的参数。
- `files` 记录已提交 CSV 的摘要。三个文件齐备并通过核对后，才能检查完整结果、绘图和发布。
- `evaluation_progress.json` 单独记录各指标已处理的输入范围，`progress_sha256` 校验它的内容。该记录与指标文件一同提交，不是用户参数，也不以有收益记录的最后一天替代已处理信号日。
- `completed_at` 是评估完成时间，供 README 使用。

Validate 通过后暂存验证记录，Evaluate 处理完成后清除该记录。各项指标实际算到哪一天，由各自 CSV 的最后一个结果日决定。

## overview.png：评估总览图

展示 IC、分层与 Top 净值、换手率及参考相关性。仅在完整结果检查通过后绘制。

图中展示方式根据验证期 IC 均值与波动之比的绝对值选择，优先保持 `direction` 指定的方向（`auto` 使用训练期原始 IC 定向），测试期不参与选择。多条持有期组合曲线按各自的观测序号对齐后取均值，不把不同起点的收益拼成一条复利曲线。

## audit.csv：已有独立验证结果

由 Factor Validate 生成，Evaluate 不执行独立复算。常见字段为 `date, code, expected_value, stored_value, abs_diff`，另有验证诊断列。因子包评估需要检查此文件及对应的验证记录；直接评分不需要它。

## 更新已有结果

日更沿用已有设置，从各指标首个尚未处理且可结算的信号日起续算；参考数据分别记录进度。分项计算只更新选定指标；其余指标的参数、进度或文件摘要不匹配时，本次操作失败，不覆盖原文件。相关性沿用 IC 和组合收益的股票筛选口径，也受退出行情可用性的限制。无法续算时，日更会报告具体原因。历史修订或评估口径变化需要单独处理。
