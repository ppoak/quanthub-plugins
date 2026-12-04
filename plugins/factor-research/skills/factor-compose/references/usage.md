# 使用说明

## 配置与运行

`class` 用 `module:Class` 导入模块中的类，或用 `./path/to/file.py:Class` 导入相对于项目根目录的脚本。嵌套类写作 `module:Outer.Inner`。`params` 传给构造函数，`inputs` 传给 `run()`，`$config` 引用其他配置。

以下 `config/workflow.yaml` 将数据集 ID 传给训练步骤的 `run(dataset=...)`。例如，使用[扩展示例](../examples/extensions.py)中的 `Study` 时，训练配置设置 `composer` 和 `as_of`，由 Workflow 提供 `dataset`：

```yaml
class: factor_compose:Workflow
params:
  name: example
  steps:
    - id: prepared
      stage: config/preprocessor.yaml
    - id: composed
      stage: config/training.yaml
      inputs:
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

中断后重发同一命令。`auto` 接回唯一匹配的未完成运行；没有待恢复的运行时新建。有多个匹配项时用 `--resume <run_id>` 指定。待恢复运行的配置、代码、输入版本或检查点校验失败时停止。省略 `--resume` 始终开启新运行。

Workflow 按 Store 名称保存进度；未配置 Store 时使用工作流名称。训练流程决定恢复粒度：[示例 `Study`](../examples/extensions.py) 加载已保存的模型继续评分，或重训尚未保存模型的那一折。Python 入口为 `run("config/workflow.yaml", resume="auto")`，`resume` 也接受运行编号。

## 保存评分

训练结果的 `signals` 指向评分目录。通过 `Store.read_scores(result)` 读取已完成运行的评分；单独保存预测用 `Store.write_prediction(name, scores)`，返回 `prediction_path`。

| 产物 | 位置与内容 |
| --- | --- |
| 冻结数据 | `$ARTIFACTS/compositions/datasets/<dataset_id>/`，含日分区和数据说明 |
| 模型与评分 | `$ARTIFACTS/compositions/<name>/<run_id>/` 下的 `models/`、`signals/` |
| 运行记录 | 同一运行目录下的 `run.json`，记录设置、进度和错误 |
| 单独预测 | `$ARTIFACTS/compositions/predictions/<name>/` 下的日分区 |

## 运行评估

将已完成训练的 `signals` 目录传给 Factor Evaluate。将 `<factor-evaluate-skill>` 替换为该 Skill 的安装目录，`<signals>` 和 `<run_id>` 用训练结果中的值：

```sh
uv run --locked python "<factor-evaluate-skill>/scripts/run_evaluate.py" \
  --factor-data "<signals>" --factor-column score --artifacts "evaluations/<run_id>" \
  --operation evaluate --operation check --operation plot
```

评估日期满足 `begin <= train_end < validation_end < end`，行情须覆盖持有期退出日。评估按自身的价格和持有期设置计算，与训练标签分别配置。指标、检查和图表写入 `evaluations/<run_id>/score/`；日期参数和参考因子见 [Factor Evaluate](../../factor-evaluate/SKILL.md)。
