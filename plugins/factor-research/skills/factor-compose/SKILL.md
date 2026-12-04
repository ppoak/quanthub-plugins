---
name: factor-compose
description: 准备因子数据、训练合成模型并保存评分，使用 Factor Evaluate 评估评分目录。
---

# Factor Compose

通过 YAML 准备因子数据、训练模型并生成评分。扩展预处理器、模型或训练流程时，参阅[开发说明](references/development.md)。

## 安装

在 Python 3.12+ 的 uv 项目中，按 [Releases](https://github.com/ppoak/quanthub-plugins/releases) 的发布说明选择 `factor-compose` 和 `factor-protocol` 的 wheel：

```sh
uv add "factor-protocol @ https://github.com/ppoak/quanthub-plugins/releases/download/factor-protocol@<factor-protocol-version>/factor_protocol-<factor-protocol-version>-py3-none-any.whl" "factor-compose @ https://github.com/ppoak/quanthub-plugins/releases/download/factor-compose@<factor-compose-version>/factor_compose-<factor-compose-version>-py3-none-any.whl"
```

用发布标签中的版本号替换占位符。按模型需要安装额外依赖；在其他环境用 `uv sync --locked` 同步项目依赖。

## 用法

在研究项目的 `.env` 中配置[数据与产物路径](../factor-protocol/SKILL.md#项目路径配置)，从项目根目录运行：

```sh
uv run --locked python -m factor_compose --config config/training.yaml
```

数据准备返回数据集 ID；训练返回 `run_id` 和产物路径。Workflow 在 `results` 中按步骤 ID 返回结果。命令将 JSON 写入标准输出、日志写入标准错误，失败时以非零状态退出。

- [配置与运行](references/usage.md#配置与运行)：用 Workflow 串联数据准备和训练。
- [断点续跑](references/usage.md#断点续跑)：用 `--resume auto` 启动和恢复运行。
- [运行评估](references/usage.md#运行评估)：用 Factor Evaluate 读取 `signals` 评分目录。

## 问题处理

查看终端错误和运行目录的 `run.json`。导入失败时核对 `class` 和项目目录；模型加载失败时检查模型类和训练依赖；数据问题按 `date, code` 定位。评估问题见 [Factor Evaluate](../factor-evaluate/SKILL.md#问题处理)。
