# 开发说明

将业务类定义在可导入的模块或类中，按[配置与运行](usage.md#配置与运行)的格式引用。

| 接口 | 使用方法 |
| --- | --- |
| Preprocessor | 实现 `read()` 读取数据，`transform(frame)` 处理特征和训练目标 |
| Composer | 实现 `fit(data, context=...)` 训练模型、`predict(data)` 返回评分 |
| Workflow | 按步骤运行配置，或覆盖 `run()` 实现滚动训练和选参 |
| Store | 保存数据、模型、评分和运行记录 |

## 准备数据

`Preprocessor.run()` 默认整表读取、转换并冻结数据，返回数据集 ID。每个日度 `date` 和字符串 `code` 组合唯一；`features` 指定特征顺序，`ret` 和 `exit_date` 分别是默认训练标签及其可知日期。

分批计算时，在 `run()` 中调用 `Store.freeze`，传入 `batch_plan`（批次 ID 到交易日列表）、`produce(batch_id)` 和 `identify_inputs()`。输入版本应覆盖源文件内容、额外代码依赖和计算参数。Store 校验生产函数和已保存的分区，只调用缺失批次，并用全部批次生成清单。每批保留完整横截面和所需的预热数据。

用 `read_dataset` 按日期和特征读回数据，或用 `scan_dataset` 在 DuckDB 中查询；用 `load_preprocessor` 读取保存的处理状态。

## 训练与预测

`Context` 提供训练截止日、有序特征、目标列及可选的验证数据、权重和随机种子。训练和选参只使用当时可见的特征与已兑现收益。用 `Preprocessor.labeled` 筛选标签；`strict=True` 仅保留截止日前已兑现的收益。

`predict` 为输入的每个 `date, code` 返回一条评分。`score` 为有限数值或空值。

## 保存与恢复

用 `Store.start` 创建运行，`save_model` 保存模型及数据集 ID、特征顺序和训练截止日，`write_scores` 保存评分。成功时调用 `complete` 并返回 `result(run_id)`；失败时用 `fail` 记录原因。

在 `Preprocessor` 和 `Composer` 中实现 `resume_identity()`：有外部输入时返回可校验的版本字典，无外部输入时返回 `{}`，无法验证时返回 `None`。运行期间保持输入稳定。恢复模型时使用可信产物和匹配的依赖版本。

业务流程定义保存时机和恢复粒度。参阅[扩展示例](../examples/extensions.py)的 `Study`，或运行[合成示例](../examples/workflow.py)查看数据、模型和评分的交接。
