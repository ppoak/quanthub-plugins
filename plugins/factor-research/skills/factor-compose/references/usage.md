# 使用说明

## 配置与运行

YAML 的 `class` 用冒号分隔来源和类名。`models.py:Linear` 从 Python 模块 `models.py` 导入 `Linear`。模块名用点分隔，每段须是非关键字的 Python 标识符。

从项目内的 `.py` 文件导入时，路径以 `./` 开头，用 `/` 分隔，相对于启动命令时的项目目录。例如 `./models.py:Linear` 或 `./scripts/composer.py:Models.Linear`（嵌套类）。

`params` 传入构造参数，`inputs` 传入 `run()` 参数，`$config` 引用其他配置。单独运行训练配置：

```sh
uv run --locked python -m factor_compose --config config/training.yaml
```

以下 Workflow 先准备数据，再用 `$ref` 将 dataset ID 传给训练步骤：

```yaml
class: factor_compose:Workflow
params:
  name: example
  steps:
    - id: prepared
      stage: config/preprocessor.yaml
    - id: composed
      stage: config/training.yaml
      params:
        dataset: {$ref: prepared}
```

步骤的 `params` 覆盖阶段配置中的同名参数。`$ref` 也可读取结果字段，例如 `{$ref: composed.run_id}`。嵌套 Workflow 时，将引用内层结果的 `$ref` 写在使用该结果的阶段配置文件中。

要保存步骤摘要，在 Workflow 的 `params` 中设置 `store: {class: 'factor_compose:Store', params: {name: example}}`。摘要写入 `$ARTIFACTS/compositions/example/<run_id>/run.json`。

```sh
uv run --locked python -m factor_compose --config config/workflow.yaml
```

在 Python 中按步骤 ID 读取训练结果：

```python
from factor_compose import run

result = run("config/workflow.yaml")
prediction = result["results"]["composed"]
```

## 断点续跑

从同一个项目目录启动，保持 `ARTIFACTS` 不变：

```sh
uv run --locked python -m factor_compose --config config/workflow.yaml --resume auto
```

中断后重发同一命令。有唯一匹配的未完成运行时，插件接回原 `run_id`；没有未完成运行则新建。有多个匹配项时用 `--resume <run_id>` 选一个。能找到旧运行但配置、代码或输入版本对不上时，会报错，不接用旧成果。想另开一次实验就不传 `--resume`。

已有 YAML 无需修改。标准 Workflow 用原有 Store；没配置 Store 时，续跑模式按工作流名称保存进度。自定义训练流程需支持断点；仓内 `Study` 示例可恢复已保存的模型，并重做未完成的评分。训练中途没有模型检查点时，重训未完成的这一折。

Python 可用 `run("config/workflow.yaml", resume="auto")`，或把 `resume` 设为要接回的运行编号。

## 保存评分

训练流程使用 Store 保存结果：

```python
store.write_scores(run_id, predictions)
store.complete(run_id)
prediction = store.result(run_id)
```

评分须包含唯一、非空的日度 `date, code` 和数值 `score`，允许缺失评分。`prediction["signals"]` 是保存后的评分目录。也可通过 `store.write_prediction(name, scores)` 单独保存预测，其返回值的 `prediction_path` 指向评分目录。

| 产物 | 位置与内容 |
| --- | --- |
| 冻结数据 | `$ARTIFACTS/compositions/datasets/<dataset_id>/`，含日分区和数据说明 |
| 模型与评分 | `$ARTIFACTS/compositions/<name>/<run_id>/` 下的 `models/`、`signals/` |
| 运行记录 | 同一运行目录下的 `run.json`，记录设置、进度和错误 |
| 单独预测 | `$ARTIFACTS/compositions/predictions/<name>/` 下的日分区 |

`read_scores(prediction)` 读取评分；训练结果输入会检查运行完成状态及文件是否变化。

## 运行评估

将评分目录传给 Factor Evaluate 的 `--factor-data`。下例用 `--artifacts` 将本次评估写到项目中的独立目录。`<path-to-skill>` 指 Factor Evaluate 的实际安装目录：

```python
import subprocess
import sys

subprocess.run(
    [sys.executable, "<path-to-skill>/scripts/run_evaluate.py",
     "--factor-data", prediction["signals"],
     "--factor-column", "score",
     "--artifacts", "evaluations/" + prediction["run_id"],
     "--operation", "evaluate", "--operation", "check", "--operation", "plot"],
    check=True,
)
```

该命令计算全部三项指标并检查、绘图。只计算一项时追加 `--task ic`、`--task portfolio` 或 `--task correlation`；参考因子用 `--reference-factor` 指定。

评估日期默认读取项目配置，可用 `--begin`、`--train-end`、`--validation-end`、`--end` 覆盖。训练期和验证期截止日须位于评估区间内，行情须覆盖持有期退出日。评估前确认训练完成及评分范围，不要求因子包或 Validate 记录。

评估结果保存到指定目录下的 `score/`。文件含义见[评估产物](../../factor-evaluate/references/evaluation-artifacts.md)，单独检查、绘图及重新计算见 [Factor Evaluate](../../factor-evaluate/SKILL.md)。
