# 使用说明

## 配置与运行

YAML 的 `class` 用冒号分隔来源和类名。`models.py:Linear` 只导入 Python 模块 `models.py`，导入失败不会改读同名文件。模块名用点分隔，每一段都必须是 Python 标识符，且不能是关键字。

读取项目内的 `.py` 文件必须以 `./` 开头，例如 `./models.py:Linear` 或 `./scripts/composer.py:Models.Linear`（嵌套类）。路径相对于启动命令时的项目目录，而非 YAML 所在目录；不接受绝对路径或反斜杠。原配置中的 `composition_zoo/.../composer.py:Linear` 应改为 `./composition_zoo/.../composer.py:Linear`。

`params` 传入构造参数，`inputs` 传入 `run()` 参数。`$config` 读取其他配置。单独运行时，在配置中给出所需输入，例如在训练配置里指定已经准备好的 dataset ID：

```sh
uv run --locked python -m factor_compose --config config/training.yaml
```

需要先准备数据、再把本次得到的 dataset ID 交给训练时，才使用外层 Workflow。它用 `$ref` 读取前面步骤的返回值，不必手工复制 ID：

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

`preprocessor.yaml` 选择数据准备类，`training.yaml` 选择训练 Workflow 和模型。步骤按顺序执行，步骤内的 `params` 覆盖阶段配置的同名参数。`$ref` 可读取结果字段，例如 `{$ref: composed.run_id}`。

若一步又调用一个 Workflow，引用内层步骤结果的 `$ref` 应写在内层步骤加载的阶段配置文件里；直接写在内层 `steps` 中的引用会先由外层解析。

默认情况下，外层 Workflow 只返回 `results`，不创建自己的 run ID 或 `run.json`。上例中的 `prepared` 是可复用的 dataset ID，`composed.run_id` 才是包含模型和评分的训练运行。多个训练步骤各自保留 run ID，互不覆盖；某一步失败时，后续步骤不会执行，已完成步骤的产物仍在原处。

原先读取顶层 `run_id`、`artifacts` 或 `signals` 的调用方，应改读相应训练步骤的结果。若确实需要单独留存整次编排记录，在外层 `params` 中显式设置 `store: {class: 'factor_compose:Store', params: {name: example}}`，即可保留原有的顶层运行信息和 `$ARTIFACTS/compositions/example/<run_id>/run.json`。这份记录用于查看步骤摘要，评分仍从训练步骤读取。

```sh
uv run --locked python -m factor_compose --config config/workflow.yaml
```

Python 使用相同配置：

```python
from factor_compose import run

result = run("config/workflow.yaml")
prediction = result["results"]["composed"]
```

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
