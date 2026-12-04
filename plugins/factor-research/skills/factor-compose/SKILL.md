---
name: factor-compose
description: 准备因子数据、训练合成模型并保存评分，使用 Factor Evaluate 评估评分目录。
---

# Factor Compose

优先使用项目已有的 Python 3.12+ 环境，按下文安装缺少的依赖。

通过 YAML 运行数据准备和模型训练，使用 Store 保存模型、评分和运行记录。配置方法见[使用说明](references/usage.md)，编写模型和训练流程见[开发说明](references/development.md)。

## 安装

先检查项目已有的 Python 包。缺少或需更新时，从 [Releases](https://github.com/ppoak/quanthub-plugins/releases) 选择 `factor-compose@版本号`，并按其说明选择兼容的 `factor-protocol` 版本，在已有 uv 项目目录一起安装：

```sh
uv add "factor-protocol @ https://github.com/ppoak/quanthub-plugins/releases/download/factor-protocol@<factor-protocol-version>/factor_protocol-<factor-protocol-version>-py3-none-any.whl" "factor-compose @ https://github.com/ppoak/quanthub-plugins/releases/download/factor-compose@<factor-compose-version>/factor_compose-<factor-compose-version>-py3-none-any.whl"
```

将命令中的版本占位符替换为实际发布版本，不带 `v`；文件名以 Release 附件为准。两个包的版本分别选择，无需相同。仅使用 Python 包无需安装插件。保留项目的 `pyproject.toml` 和 `uv.lock`，其他环境运行 `uv sync --locked`。复用已有环境和配置。

额外的模型库按所用模型安装。项目路径见 [Factor Protocol](../factor-protocol/SKILL.md#项目路径配置)，仅补充所需配置。

## 用法

在目标项目 `.env` 设置 `DATA` 和 `ARTIFACTS`，然后从该项目目录运行：

```sh
uv run --locked python -m factor_compose --config config/training.yaml
```

`--config` 指向要运行的配置。数据准备返回 dataset ID，训练返回 run ID 和产物路径。Workflow 按顺序运行多个配置，在 `results` 中按步骤 ID 返回结果。

需要断点续跑时，在原命令后加 `--resume auto`，中断后重发同一条命令。YAML 不用新增字段；不加参数仍开始新运行。支持的入口和接回指定运行的方法见[断点续跑](references/usage.md#断点续跑)。

日志写入标准错误流，JSON 结果写入标准输出。运行失败时返回非零状态码。

训练完成后，将返回结果中的 `signals` 目录传给 [Factor Evaluate](../factor-evaluate/SKILL.md)。下方 `<path-to-skill>` 指 Factor Evaluate 的实际安装目录：

```python
import subprocess
import sys

subprocess.run([
    sys.executable, "<path-to-skill>/scripts/run_evaluate.py",
    "--factor-data", prediction["signals"],
    "--factor-column", "score",
    "--artifacts", "evaluations/" + prediction["run_id"],
], check=True)
```

`prediction` 是已完成训练的返回结果。评估从 `signals` 读取每日的 `date, code, score`，计算 IC、组合收益和相关性。上例用 `--artifacts` 覆盖评估输出根，结果写入项目的 `evaluations/<run_id>/score/`，不修改训练产物。参考因子、日期及绘图操作见 [Factor Evaluate 用法](../factor-evaluate/SKILL.md)。

## 注意事项

- 每个交易日、证券代码只能有一条评分。`code` 保持字符串，`score` 可为空，不能包含无穷值。
- 训练和选参只使用预测时已经可知的特征与已兑现收益；保存训练截止日、特征顺序和数据来源。
- 数据准备和训练须使用相同的项目目录与 `ARTIFACTS`。评估前确认训练成功结束，不同实验使用不同的评估结果目录。
- 评估日期须满足 `begin <= train_end < validation_end < end`。训练使用的收益标签与正式评估参数分别设置，不能直接当作同一结果。
- [合成示例](examples/workflow.py)在临时目录展示训练和评分保存，结束后清理示例产物，不运行历史评估。

## 问题处理

先查看终端错误和对应运行目录的 `run.json`。

- 配置类无法导入：检查 `class` 中的模块名、类名和当前项目目录。
- 数据列、日期或评分重复：检查数据准备结果，按 `date, code` 定位重复或缺失记录。
- 运行未完成：核对项目目录、`ARTIFACTS` 和 run ID，再继续同一运行。文件校验不通过时不要复用该断点。
- 模型加载失败：使用训练时的依赖版本，并确认模型类仍可导入。
- 评估失败：检查评估日期、行情、行业和参考因子，按 [Factor Evaluate 问题处理](../factor-evaluate/SKILL.md#问题处理)排查。
